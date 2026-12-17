# Карта адресов из Telegram-канала (бесплатно, без сервера)

1. Создайте репозиторий на GitHub и загрузите туда все файлы.
2. Settings → Secrets and variables → Actions → вкладка **Variables**: добавьте
   - `CHANNEL` = имя публичного канала без @
   - `MAX_PAGES` = `100` (для первой полной выгрузки; потом можно удалить или поставить 5)
3. (Необязательно) вкладка **Secrets**: `ANTHROPIC_API_KEY` — включает запасной LLM-разбор.
4. Settings → Pages → Source: *Deploy from a branch*, ветка `main`, папка `/docs`.
5. Actions → *update-map* → Run workflow.
6. Карта: `https://ВАШ_ЛОГИН.github.io/ИМЯ_РЕПО/`

После запуска во вкладке Actions → ваш запуск → **Artifacts** можно скачать
`last-100-addresses.txt` — предложение из последних 100 сообщений с адресами.
