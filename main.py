import html
import json
import os
import threading
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

FH_TOKEN = os.getenv("FH_TOKEN", "")
TG_TOKEN = os.getenv("TG_BOT_TOKEN", "")
TG_CHAT = str(os.getenv("TG_CHAT_ID", ""))
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

POLL_SECONDS = int(os.getenv("POLL_SECONDS", "60"))
MIN_BUDGET = int(os.getenv("MIN_BUDGET", "0"))
MAX_BIDS = int(os.getenv("MAX_BIDS", "15"))
DEFAULT_DAYS = int(os.getenv("DEFAULT_DAYS", "5"))

MY_NAME = os.getenv("MY_NAME", "Ім'я")
MY_PROFILE = os.getenv("MY_PROFILE", "Python-розробник, 4 роки досвіду.")

KEYWORDS_RAW = os.getenv(
    "KEYWORDS",
    "python,бот,telegram,парсер,скрипт,автоматизація",
)
EXCLUDE_RAW = os.getenv(
    "EXCLUDE",
    "безкоштовно,тестове завдання,стажування",
)

KEYWORDS = []
for item in KEYWORDS_RAW.split(","):
    item = item.strip().lower()
    if item:
        KEYWORDS.append(item)

EXCLUDE = []
for item in EXCLUDE_RAW.split(","):
    item = item.strip().lower()
    if item:
        EXCLUDE.append(item)

FH_API = "https://api.freelancehunt.com/v2"
TG_API = "https://api.telegram.org/bot" + TG_TOKEN
SEEN_FILE = Path(__file__).with_name("seen.json")

FH_HEADERS = {
    "Authorization": "Bearer " + FH_TOKEN,
    "Accept-Language": "uk",
    "Content-Type": "application/json",
}

PROJECTS = {}
AWAITING_PRICE = {"pid": None}


def tg(method, **payload):
    url = TG_API + "/" + method
    try:
        response = requests.post(url, json=payload, timeout=60)
    except requests.RequestException as error:
        print("Telegram " + method + " збій:", error)
        return None
    if not response.ok:
        print("Telegram " + method + " помилка:", response.text[:300])
        return None
    data = response.json()
    return data.get("result")


def send(text, buttons=None, html=False):
    payload = {
        "chat_id": TG_CHAT,
        "text": text[:4000],
        "disable_web_page_preview": True,
    }
    if html:
        payload["parse_mode"] = "HTML"
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    return tg("sendMessage", **payload)


def project_buttons(pid):
    return [
        [
            {"text": "Беру", "callback_data": "ok:" + pid},
            {"text": "Пропустити", "callback_data": "no:" + pid},
        ]
    ]


def draft_buttons(pid):
    return [
        [{"text": "Готово, показати для подачі", "callback_data": "send:" + pid}],
        [
            {"text": "Перегенерувати", "callback_data": "regen:" + pid},
            {"text": "Скасувати", "callback_data": "cancel:" + pid},
        ],
    ]


def fetch_projects(page=1):
    url = FH_API + "/projects"
    params = {"page[number]": page}
    response = requests.get(url, headers=FH_HEADERS, params=params, timeout=30)
    response.raise_for_status()
    data = response.json()
    return data.get("data", [])


def project_info(project):
    attributes = project.get("attributes", {})

    budget = attributes.get("budget")
    if not budget:
        budget = {}

    amount = budget.get("amount")
    currency = budget.get("currency", "UAH")

    bid_count = attributes.get("bid_count", 0)
    if not bid_count:
        bid_count = 0

    description = attributes.get("description")
    if not description:
        description = ""

    links = project.get("links", {})
    self_link = links.get("self", {})
    if not self_link:
        self_link = {}
    url = self_link.get("web", "")

    return {
        "id": str(project["id"]),
        "title": attributes.get("name", ""),
        "description": description,
        "budget": amount,
        "currency": currency,
        "bids": bid_count,
        "url": url,
    }


def matches(info):
    text = info["title"] + " " + info["description"]
    text = text.lower()

    if KEYWORDS:
        found = False
        for keyword in KEYWORDS:
            if keyword in text:
                found = True
                break
        if not found:
            return False

    for keyword in EXCLUDE:
        if keyword in text:
            return False

    if MIN_BUDGET and info["budget"] is not None:
        if info["budget"] < MIN_BUDGET:
            return False

    if info["bids"] > MAX_BIDS:
        return False

    return True


def generate_comment(info, price, days):
    prompt = (
        "Напиши відгук фрілансера на проєкт українською мовою.\n"
        "Вимоги: 5-8 речень, діловий але живий тон, без емодзі і без шаблонних "
        "фраз типу «з радістю допоможу». Покажи, що зрозумів суть задачі, коротко "
        "опиши підхід до виконання, постав 1-2 уточнюючих питання. "
        "Не вигадуй досвід, портфоліо чи технології, яких немає в даних "
        "про виконавця. Вкажи вартість і строк. Поверни лише текст відгуку.\n\n"
        "Виконавець: " + MY_NAME + ". " + MY_PROFILE + "\n"
        "Моя ціна: " + str(price) + " " + info["currency"]
        + ", строк: " + str(days) + " дн.\n\n"
        "Проєкт: " + info["title"] + "\nОпис:\n" + info["description"][:4000]
    )

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + GEMINI_MODEL
        + ":generateContent"
    )
    headers = {
        "x-goog-api-key": GEMINI_KEY,
        "Content-Type": "application/json",
    }
    body = {"contents": [{"parts": [{"text": prompt}]}]}

    response = requests.post(url, headers=headers, json=body, timeout=90)
    response.raise_for_status()

    data = response.json()
    candidates = data["candidates"]
    first = candidates[0]
    content = first["content"]
    parts = content["parts"]

    text = ""
    for part in parts:
        text += part.get("text", "")
    return text.strip()


def load_seen():
    if not SEEN_FILE.exists():
        return set()
    content = SEEN_FILE.read_text()
    items = json.loads(content)
    return set(items)


def save_seen(seen):
    items = sorted(seen)
    items = items[-5000:]
    SEEN_FILE.write_text(json.dumps(items))


def announce(info):
    PROJECTS[info["id"]] = {
        "info": info,
        "price": None,
        "days": None,
        "draft": None,
    }

    if info["budget"]:
        budget = str(info["budget"]) + " " + info["currency"]
    else:
        budget = "не вказано"

    text = (
        "Новий проєкт: " + info["title"] + "\n"
        "Бюджет: " + budget + " | Ставок: " + str(info["bids"]) + "\n"
        + info["url"] + "\n\n"
        + info["description"][:2800]
    )

    send(text, project_buttons(info["id"]))


def monitor_loop():
    seen = load_seen()
    first_run = not seen

    while True:
        try:
            projects = fetch_projects()

            for project in projects:
                info = project_info(project)

                if info["id"] in seen:
                    continue

                seen.add(info["id"])

                if not first_run and matches(info):
                    announce(info)

            first_run = False
            save_seen(seen)

        except requests.HTTPError as error:
            status = error.response.status_code
            body = error.response.text[:200]
            print("FH HTTP помилка:", status, body)
        except Exception as error:
            print("Помилка моніторингу:", error)

        time.sleep(POLL_SECONDS)


def parse_price(text):
    cleaned = text.replace(",", " ")
    tokens = cleaned.split()

    if not tokens:
        return None
    if len(tokens) > 2:
        return None

    for token in tokens:
        if not token.isdigit():
            return None

    price = int(tokens[0])

    if len(tokens) == 2:
        days = int(tokens[1])
    else:
        days = DEFAULT_DAYS

    if price <= 0:
        return None
    if days <= 0:
        return None

    return price, days


def make_draft(pid):
    project = PROJECTS[pid]

    send("Генерую відгук...")

    try:
        draft = generate_comment(project["info"], project["price"], project["days"])
        project["draft"] = draft
    except Exception as error:
        print("Gemini помилка:", error)
        send(
            "Не вдалося згенерувати відгук (" + str(error) + ").\n"
            "Надішліть свій текст відгуку повідомленням, і я його використаю."
        )
        project["draft"] = None
        AWAITING_PRICE["pid"] = None
        project["await_text"] = True
        return

    show_draft(pid)


def show_draft(pid):
    project = PROJECTS[pid]
    info = project["info"]

    text = (
        "Чернетка відгуку на «" + info["title"] + "»\n"
        "Ціна: " + str(project["price"]) + " " + info["currency"]
        + ", строк: " + str(project["days"]) + " дн.\n\n"
        + project["draft"] + "\n\n"
        "Можете надіслати свій текст повідомленням, щоб замінити чернетку."
    )

    send(text, draft_buttons(pid))


def on_callback(cb):
    tg("answerCallbackQuery", callback_query_id=cb["id"])

    data = cb["data"]
    action, _, pid = data.partition(":")

    project = PROJECTS.get(pid)
    if not project:
        send("Цей проєкт уже неактуальний (бот перезапускався).")
        return

    if action == "no":
        PROJECTS.pop(pid, None)
        send("Пропущено. Продовжую моніторинг.")

    elif action == "ok":
        AWAITING_PRICE["pid"] = pid
        info = project["info"]
        send(
            "Введіть вашу ціну в " + info["currency"]
            + " для «" + info["title"] + "».\n"
            "Можна вказати і строк у днях: «5000 7». Без строку буде "
            + str(DEFAULT_DAYS) + " дн."
        )

    elif action == "regen":
        make_draft(pid)

    elif action == "cancel":
        PROJECTS.pop(pid, None)
        send("Скасовано. Продовжую моніторинг.")

    elif action == "send":
        draft = project.get("draft")
        if not draft:
            send("Немає тексту відгуку.")
            return

        info = project["info"]
        escaped = html.escape(draft)

        text = (
            "Ціна: <b>" + str(project["price"]) + " " + info["currency"] + "</b>\n"
            "Строк: <b>" + str(project["days"]) + " дн.</b>\n\n"
            "Текст відгуку (натисніть, щоб скопіювати):\n"
            "<pre>" + escaped + "</pre>"
        )

        if info["url"]:
            buttons = [[
                {"text": "Відкрити проєкт і подати ставку", "url": info["url"]}
            ]]
        else:
            buttons = None

        send(text, buttons, html=True)
        PROJECTS.pop(pid, None)


def on_message(msg):
    text = msg.get("text")
    if not text:
        return

    text = text.strip()
    if not text:
        return

    pid = AWAITING_PRICE["pid"]
    if pid and pid in PROJECTS:
        parsed = parse_price(text)
        if not parsed:
            send("Не розумію. Введіть число, наприклад «5000» або «5000 7» (ціна і дні).")
            return

        price, days = parsed
        PROJECTS[pid]["price"] = price
        PROJECTS[pid]["days"] = days
        AWAITING_PRICE["pid"] = None
        make_draft(pid)
        return

    for pid, project in PROJECTS.items():
        has_price = project.get("price")
        has_draft = project.get("draft") or project.get("await_text")
        if has_price and has_draft:
            project["draft"] = text
            project["await_text"] = False
            show_draft(pid)
            return

    send("Зараз немає активних дій. Чекаю нові проєкти.")


def telegram_loop():
    offset = None

    while True:
        try:
            url = TG_API + "/getUpdates"
            params = {
                "timeout": 50,
                "offset": offset,
                "allowed_updates": json.dumps(["message", "callback_query"]),
            }

            response = requests.get(url, timeout=70, params=params)
            data = response.json()
            updates = data.get("result", [])

            for update in updates:
                offset = update["update_id"] + 1

                callback = update.get("callback_query")
                message = update.get("message")

                if callback:
                    src = callback["message"]["chat"]
                else:
                    src = (message or {}).get("chat", {})

                if str(src.get("id")) != TG_CHAT:
                    continue

                if callback:
                    on_callback(callback)
                else:
                    on_message(message)

        except Exception as error:
            print("Telegram цикл, помилка:", error)
            time.sleep(5)


def main():
    missing = []

    if not FH_TOKEN:
        missing.append("FH_TOKEN")
    if not TG_TOKEN:
        missing.append("TG_BOT_TOKEN")
    if not TG_CHAT:
        missing.append("TG_CHAT_ID")
    if not GEMINI_KEY:
        missing.append("GEMINI_API_KEY")

    if missing:
        raise SystemExit("Заповніть у .env: " + ", ".join(missing))

    print("Старт. Інтервал " + str(POLL_SECONDS) + "с, модель " + GEMINI_MODEL)

    send("Бот запущено. Повідомлю, коли з'являться підходящі проєкти.")

    monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
    monitor_thread.start()

    telegram_loop()


if __name__ == "__main__":
    main()