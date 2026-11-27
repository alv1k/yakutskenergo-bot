# yakutskenergo-bot — Бот + дашборд Якутскэнерго

Общие правила инфраструктуры — в корневом `/home/alvik/AGENTS.md`.

- Прод на NL-ноде: `yaenergo-telegram-bot` (venv, `bot.py`), Streamlit-дашборд :8501 (`/yaenergo_notifier_admin_panel/`, SSH reverse tunnel через DE nginx), `yaenergo-proxy.service` (Xray client → `ru-server.tiinservice.online:8443`) для обхода геоблоков при парсинге.
- Модули: `scraper.py`, `address_parser_v2.py`, `database.py`, `dashboard.py`; тесты `tests/` (pytest).
