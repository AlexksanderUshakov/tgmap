# Карта домов из Telegram-канала (бесплатно, без сервера)

На карте всегда последние 100 постов с адресом. Старше 100 автоматически убираются.

1. Загрузите файлы в репозиторий GitHub.
2. Settings → Actions → Variables: `CHANNEL` = имя канала без @. `MAX_PAGES` можно не задавать (по умолчанию 8 страниц, ~160 свежих постов).
3. (Необязательно) Secrets: `ANTHROPIC_API_KEY` для разбора постов нестандартного формата.
4. Settings → Pages: ветка `main`, папка `/docs`.
5. Actions → update-map → Run workflow.

Старые файлы можно удалить из репозитория: `data/state.json`, `data/geocache.json`, `data/last_100_addresses.txt`.
Если что-то не нашлось, список лежит в `data/unresolved.txt`.
