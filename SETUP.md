# Настройка Rizhiy Kot

Пошагово, без секретов в файлах. Всё, что нужно хранить, живёт только в
GitHub Actions Secrets.

---

## 1. Buffer: организация и канал

1. В Buffer убедитесь, что Instagram **@rizhiykot.khaolak** подключён.
2. Возьмите три значения:
   - `organization id` — в настройках организации;
   - `channel id` — у подключённого Instagram-канала;
   - API key — в настройках API.

CLI-команды для проверки, что вы смотрите на правильный канал:

```bash
buffer channels list --organization-id <ORG> --json
buffer posts list --organization-id <ORG> --channel-id <CHANNEL> --json
```

Если `channels list` показывает аккаунт DateFlow — вы взяли не ту
организацию. Остановитесь и проверьте ещё раз.

---

## 2. GitHub Secrets

Settings → Secrets and variables → Actions → New repository secret.

Обязательные для публикации:

| Имя | Откуда |
|---|---|
| `RIZHIYKOT_BUFFER_API_KEY` | кабинет Buffer |
| `RIZHIYKOT_BUFFER_ORG_ID` | кабинет Buffer |
| `RIZHIYKOT_BUFFER_CHANNEL_ID` | кабинет Buffer, канал @rizhiykot.khaolak |
| `RIZHIYKOT_GITHUB_TOKEN` | fine-grained token на этот репозиторий, права **Contents: write** |

Необязательные:

| Имя | Зачем |
|---|---|
| `RIZHIYKOT_TELEGRAM_BOT_TOKEN` | уведомления |
| `RIZHIYKOT_TELEGRAM_CHAT_ID` | уведомления |
| `RIZHIYKOT_GEMINI_API_KEY` | второй источник иллюстраций |

Не используйте токен с правами на другие репозитории: этому проекту достаточно
одного.

---

## 3. Первый запуск

1. Actions → **Rizhiy Kot daily** → Run workflow
2. `mode`: `dry-run` (по умолчанию)
3. Смотрите лог:

```
mode: dry run
  reel: RK-R01 'В Таиланде рыжий кот приносит удачу' for 2026-11-20 12:00 +07
    dry run: media is not generated and nothing is sent
```

Если сценарии выбраны и слоты правильные — планировщик работает.

---

## 4. Проверка перед первой живой публикацией

Три вещи, каждая обязательна:

1. **Канал тот.** Сверьте `RIZHIYKOT_BUFFER_CHANNEL_ID` с выводом
   `buffer channels list`. В логе не должно быть посторонних аккаунтов.
2. **Каталог пуст, и это правильно.** Проверьте `content/catalog.json`:
   `products: []`. Пока владелец не подтвердил цены, их публиковать нельзя.
3. **Разрешение получено.** Живая публикация создаёт реальные посты в
   Instagram. Её запускают только с явного согласия владельца магазина.

Затем: Run workflow → `mode: publish` → `confirm: PUBLISH`.
Но пока включён замок расписания (см. ниже), этот запуск тоже останется dry run.

### Замок расписания

У job `publish` в `daily.yml` стоит условие
`if: ${{ vars.RIZHIYKOT_SCHEDULE_ARMED == 'yes' }}`, а шаг выбора режима
проверяет ту же переменную повторно. Пока переменная репозитория
`RIZHIYKOT_SCHEDULE_ARMED` не равна `yes`, job вообще не стартует: ни cron, ни
ручной запуск не создают реальных постов. Это защита от случайного эфира, пока
канал не подтверждён.

Порядок снятия — строго после проверок из раздела 4:

1. Settings → Secrets and variables → Actions → Variables → New repository
   variable: `RIZHIYKOT_SCHEDULE_ARMED` = `yes`;
2. удалить строку `if:` у job `publish` в `.github/workflows/daily.yml`,
   закоммитить и запушить (без force-push);
3. прогнать один ручной `publish` + `PUBLISH` и глазами проверить очередь
   Buffer, а не только лог.

Вернуть замок = удалить переменную или поставить ей любое другое значение.

---

## 5. Что делать, если слот пропущен

| Ситуация | Что происходит |
|---|---|
| Утренний запуск упал | Вечерний (16:00) подхватит карусель 19:00 |
| Слот 12:00 пропущен | Не догоняется. Reel в 15:00 хуже, чем его отсутствие |
| Buffer недоступен | Прогон падает с ошибкой и уведомлением, слот остаётся пустым |
| Слот уже занят | Пропуск без ошибки, дубль не создаётся |

Планировать посты задним числом нельзя: Instagram покажет старую дату, и это
выглядит как сломанный аккаунт.

---

## 6. Частые ошибки

| Сообщение | Причина | Что делать |
|---|---|---|
| `refusing to publish: missing RIZHIYKOT_BUFFER_*` | не заданы секреты | добавить все три |
| `isolation check failed` | в окружении есть переменные DateFlow | проверить, какие секреты продублированы |
| `RIZHIYKOT_BUFFER_CHANNEL_ID looks like a placeholder` | оставили `default` или `0` | указать настоящий id канала |
| `buffer dry-run rejected the payload` | неверный формат ассетов | проверить, что карусель — массив изображений |
| `no valid scenes left` | сценарии не проходят валидацию | запустить `python -m rizhiykot.cli validate` |
