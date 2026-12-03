"""Бот для MAX: приём заказов на облепиху. Нужен только Python 3.8+."""
import json
import os
import re
import ssl
import time
import urllib.parse
import urllib.request
from datetime import datetime

TOKEN = os.getenv("MAX_TOKEN", "").strip()
# ID раздела "Заказы" (узнать: команда /id в этом разделе)
ORDERS_CHAT_ID = os.getenv("MAX_ORDERS_CHAT_ID", "").strip()
API = "https://platform-api2.max.ru"
CERT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "russian_ca.pem")

PRICE_PER_LITER = 150  # рублей
KG_PER_LITER = 0.6


def price(kg):
    return round(kg / KG_PER_LITER * PRICE_PER_LITER)


# подпись кнопки -> (объём, цена)
PRODUCTS = {f"{kg} кг - {price(kg)} ₽": (f"{kg} кг", price(kg)) for kg in (6, 10)}
VOLUMES = list(PRODUCTS)
DATA_DIR = os.getenv("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(DATA_DIR, "users_max.json")
CHANGE_PHONE = "Изменить номер"
NEW_ORDER = "Сделать заказ"
CANCEL = "Отмена"
CONFIRM = "Подтвердить"

sessions = {}  # chat_id -> незавершённый заказ


def api(method, path, body=None, **query):
    url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None, method=method,
        headers={"Authorization": TOKEN, "Content-Type": "application/json"},
    )
    context = ssl.create_default_context()
    if os.path.exists(CERT_FILE):
        context.load_verify_locations(CERT_FILE)
    with urllib.request.urlopen(req, timeout=60, context=context) as resp:
        return json.load(resp)


def send(user_id, text, rows=None):
    body = {"text": text}
    if rows:
        buttons = [[{"type": "message", "text": b} if isinstance(b, str)
                    else {"type": "request_contact", "text": b["text"]} for b in row]
                   for row in rows]
        body["attachments"] = [{"type": "inline_keyboard", "payload": {"buttons": buttons}}]
    api("POST", "/messages", body, user_id=user_id)


def convert(update):
    """Переводит событие MAX в простой вид, понятный функции handle."""
    kind = update.get("update_type")
    if kind == "bot_started":
        user, text, contact = update["user"], "/start", None
    elif kind == "message_created":
        msg = update["message"]
        recipient = msg.get("recipient", {})
        if recipient.get("chat_type", "dialog") != "dialog":
            # в группе бот отвечает только на /id
            if (msg.get("body", {}).get("text") or "").strip().endswith("/id"):
                api("POST", "/messages", {"text": f"ID раздела: {recipient['chat_id']}"},
                    chat_id=recipient["chat_id"])
            return None
        user, body, contact = msg["sender"], msg.get("body", {}), None
        text = body.get("text") or ""
        for att in body.get("attachments") or []:
            if att.get("type") == "contact":
                vcf = att.get("payload", {}).get("vcf_info") or ""
                found = re.search(r"TEL[^:\r\n]*:([+\d\s()\-]+)", vcf)
                if found:
                    contact = {"phone_number": found.group(1).strip()}
    else:
        return None
    if user.get("is_bot"):
        return None
    message = {"chat": {"id": user["user_id"], "type": "private"}, "text": text,
               "from": {"first_name": user.get("first_name") or user.get("name"),
                        "last_name": user.get("last_name"),
                        "username": user.get("username") or ""}}
    if contact:
        message["contact"] = contact
    return message


def normalize_phone(text):
    """Возвращает номер в виде +7XXXXXXXXXX или None."""
    if not re.fullmatch(r"[\d\s()+\-]+", text or ""):
        return None
    digits = re.sub(r"\D", "", text)
    if len(digits) == 10:
        digits = "7" + digits
    if len(digits) == 11 and digits[0] in "78":
        return "+7" + digits[1:]
    return None


def load_users():
    try:
        with open(USERS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError:
        print("Файл users.json повреждён, номера будут запрошены заново")
        return {}


def remember_phone(chat_id, phone):
    users = load_users()
    users[str(chat_id)] = phone
    with open(USERS_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=2)
    os.replace(USERS_FILE + ".tmp", USERS_FILE)


def ask_phone(chat_id):
    send(chat_id, "Оставьте номер телефона: нажмите кнопку или напишите его.",
         [[{"text": "Отправить мой номер", "request_contact": True}], [CANCEL]])


def ask_address(chat_id, phone=None):
    text = "Напишите адрес доставки: улица, дом, квартира."
    rows = [[CANCEL]]
    if phone:
        text = f"Ваш номер: {phone}\n" + text
        rows = [[CHANGE_PHONE], [CANCEL]]
    send(chat_id, text, rows)


def send_order(text):
    api("POST", "/messages", {"text": text}, chat_id=ORDERS_CHAT_ID)


def ask_volume(chat_id):
    sessions[chat_id] = {}
    send(chat_id, "Выберите объём облепихи:", [VOLUMES, [CANCEL]])


def handle(message):
    chat_id = message["chat"]["id"]
    if message["chat"].get("type") != "private":
        return
    text = (message.get("text") or "").strip()
    user = message.get("from", {})
    order = sessions.get(chat_id)

    if text == "/id":
        send(chat_id, f"Ваш ID: {chat_id}")
    elif text.startswith("/start"):
        sessions.pop(chat_id, None)
        send(chat_id, "Здравствуйте! Здесь можно заказать облепиху:\n" + "\n".join(VOLUMES), [[NEW_ORDER]])
    elif text == CANCEL:
        sessions.pop(chat_id, None)
        send(chat_id, "Заказ отменён.", [[NEW_ORDER]])
    elif text == NEW_ORDER or order is None:
        ask_volume(chat_id)
    elif "volume" not in order:
        if text not in VOLUMES:
            send(chat_id, "Выберите объём кнопкой.", [VOLUMES, [CANCEL]])
            return
        order["volume"], order["price"] = PRODUCTS[text]
        saved = load_users().get(str(chat_id))
        if saved:
            order["phone"] = saved
            ask_address(chat_id, saved)
        else:
            ask_phone(chat_id)
    elif text == CHANGE_PHONE:
        order.pop("phone", None)
        order.pop("address", None)
        ask_phone(chat_id)
    elif "phone" not in order:
        contact = message.get("contact")
        phone = None
        if contact:
            number = contact["phone_number"]
            phone = normalize_phone(number) or "+" + number.lstrip("+")
        else:
            phone = normalize_phone(text)
        if not phone:
            send(chat_id, "Не похоже на номер. Пример: +7 900 123-45-67")
            return
        order["phone"] = phone
        remember_phone(chat_id, phone)
        ask_address(chat_id, phone)
    elif "address" not in order:
        if len(text) < 5 or len(text) > 300 or text.startswith("/") or text == CONFIRM:
            send(chat_id, "Напишите адрес текстом, например: ул. Ленина, 1, кв. 5", [[CANCEL]])
            return
        order["address"] = text
        send(chat_id, f"Ваш заказ:\nОблепиха, {order['volume']}\nЦена: {order['price']} ₽\n"
             f"Телефон: {order['phone']}\nАдрес: {text}\n\nВсё верно?",
             [[CONFIRM], [CHANGE_PHONE], [CANCEL]])
    elif text == CONFIRM:
        name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))
        username = user.get("username", "")
        info = (f"НОВЫЙ ЗАКАЗ {datetime.now():%d.%m.%Y %H:%M}\n"
                f"Облепиха: {order['volume']}\nЦена: {order['price']} ₽\n"
                f"Телефон: {order['phone']}\nАдрес: {order['address']}\n"
                f"Клиент: {name}" + (f" @{username}" if username else "") + f"\nID клиента: {chat_id}")
        try:
            if not ORDERS_CHAT_ID:
                raise RuntimeError("не заполнен ORDERS_CHAT_ID")
            send_order(info)
        except Exception as e:
            print("Не удалось отправить заказ в раздел:", e)
            send(chat_id, "Не получилось передать заказ. Нажмите «Подтвердить» ещё раз чуть позже.",
                 [[CONFIRM], [CANCEL]])
            return
        sessions.pop(chat_id, None)
        send(chat_id, "Спасибо! Заказ принят, мы вам позвоним.", [[NEW_ORDER]])
    else:
        send(chat_id, "Нажмите «Подтвердить» или «Отмена».", [[CONFIRM], [CANCEL]])


def main():
    if not TOKEN:
        raise SystemExit("Не задана переменная окружения MAX_TOKEN")
    if not ORDERS_CHAT_ID:
        print("Не задана MAX_ORDERS_CHAT_ID: узнайте ID командой /id в разделе заказов")
    os.makedirs(DATA_DIR, exist_ok=True)
    marker = None
    print("Бот MAX запущен")
    while True:
        try:
            query = {"timeout": 30, "types": "message_created,bot_started"}
            if marker is not None:
                query["marker"] = marker
            data = api("GET", "/updates", **query)
            for update in data.get("updates", []):
                try:
                    message = convert(update)
                    if message:
                        handle(message)
                except Exception as e:
                    print("Ошибка обработки:", e)
            marker = data.get("marker", marker)
        except Exception as e:
            print("Ошибка:", e)
            time.sleep(5)


if __name__ == "__main__":
    main()
