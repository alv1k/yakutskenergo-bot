# yakutskenergo-bot — Бот + дашборд Якутскэнерго

Общие правила инфраструктуры — в корневом `/home/alvik/AGENTS.md`.

- Прод с 30.11.2026 на **RU Selectel** (`ru-server`, `/root/yakutskenergo-bot`, код из github.com/alv1k/yakutskenergo-bot): `yaenergo-telegram-bot.service` (venv, `bot.py`), `yaenergo-dashboard.service` (Streamlit 127.0.0.1:8501). Доступ к дашборду: `yaenergo-dash-tunnel.service` **на DE** (`ssh -L 127.0.0.1:8501 → ru-server`, в юните обязательно `ControlMaster=no` — иначе mux перехватывает и юнит падает) → DE nginx `/yaenergo_notifier_admin_panel/`. ⚠️ С Selectel **api.telegram.org напрямую недоступен** — бот ходит через drop-in `proxy.conf` (`HTTPS_PROXY=socks5h://127.0.0.1:10888`, hy2-bridge → DE; `NO_PROXY` включает yakutskenergo.ru — парсинг напрямую из РФ). `hy2-bridge.service` должен быть active (30.11: починен SNI → `mr-empeche.tiinservice.online`, DE отдаёт этот серт на :4443). БД `bot_database.db` — снапшот от 27.10.2026 (прод-БД погибла со старой NL).
- Модули: `scraper.py`, `address_parser_v2.py`, `database.py`, `dashboard.py`; тесты `tests/` (pytest).
