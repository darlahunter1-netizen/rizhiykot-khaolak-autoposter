# Настройка Rizhiy Kot

Пошагово, без секретов в файлах. Всё, что нужно хранить, живёт только в
GitHub Actions Secrets.

---

## 1. Buffer: ключ и канал

У вас в Buffer два Instagram-канала: рабочий и @rizhiykot.khaolak. Отсюда два
правила, зашитых в код: **никакого канала по умолчанию** и **никакой подстановки
чужого канала**.

Нужен **один секрет** — `RIZHIYKOT_BUFFER_API_KEY` (Personal API key из настроек
Buffer). Всё остальное workflow выясняет сам:

1. берёт организацию из вашего аккаунта;
2. ищет в ней Instagram-канал по имени `rizhiykot.khaolak`;
3. если совпадение ровно одно — работает с ним;
4. если совпадений ноль или два — **останавливается** и пишет, что нашёл.

Ничего копировать руками не нужно. Проверить, что видит CLI, можно так:

```bash
buffer account --fields 'organizations.{id,name}' --output json
buffer channels list --organization-id <ORG> --fields id,name,service,displayName
```

`channels list` не принимает `items.{...}` — это ошибка формата, а не ваша.

Если организация и впрямь не одна, задайте её явно:

```bash
gh secret set RIZHIYKOT_BUFFER_ORG_ID --repo darlahunter1-netizen/rizhiykot-khaolak-autoposter
```

Отдельный `RIZHIYKOT_BUFFER_CHANNEL_ID` больше не обязателен. Он нужен только
в одном случае: если в организации окажутся два канала с одинаковым именем —
тогда ID снимает неоднозначность.

---

## 2. GitHub Secrets

Settings → Secrets and variables → Actions → New repository secret.

Обязательные для публикации:

| Имя | Зачем |
|---|---|
| `RIZHIYKOT_BUFFER_API_KEY` | API key Buffer |
| `RIZHIYKOT_GITHUB_TOKEN` | fine-grained token на этот репозиторий, **Contents: write** — чтобы заливать медиа в Releases |

Необязательные:

| Имя | Зачем |
|---|---|
| `RIZHIYKOT_BUFFER_ORG_ID` | только если организаций несколько и нужна конкретная |
| `RIZHIYKOT_BUFFER_CHANNEL_ID` | только если имя канала неоднозначно |
| `RIZHIYKOT_TELEGRAM_BOT_TOKEN` | уведомления |
| `RIZHIYKOT_TELEGRAM_CHAT_ID` | уведомления |
| `RIZHIYKOT_GEMINI_API_KEY` | второй источник иллюстраций |

Не берите токен из старого проекта: каждая переменная здесь начинается с
`RIZHIYKOT_`, чужой ключ не подхватится, а проверка изоляции остановит прогон.

---

## 3. Проверить канал одной кнопкой

Actions → **Buffer channels (read-only)** → Run workflow. Это единственное, что
стоит запускать до эфира: команда только читает аккаунт и печатает каналы.

Ожидаемый вывод:

```
organization: discovered (…XXXX)
  instagram    rizhiykot.khaolak  <- this one
  instagram    <второй канал>
instagram channels: 2
channel: would use instagram 'rizhiykot.khaolak' (id …XXXX)
```

Если строка `<- this one` не появилась или каналов с этим именем два — workflow
скажет об этом прямо. Посты при этом не создаются: у команды нет такого кода.

---

## 4. Первый запуск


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

## 5. Проверка перед первой живой публикацией

Три вещи, каждая обязательна:

1. **Канал тот.** В логе живой прогон печатает строку вида
   `channel: instagram 'rizhiykot.khaolak' resolved from 'rizhiykot.khaolak' (id …XXXX)`.
   Убедитесь, что это он, а не второй канал. Если в организации вдруг два
   канала с этим именем, прогон остановится сам — тогда и только тогда
   задайте `RIZHIYKOT_BUFFER_CHANNEL_ID`.
2. **Каталог пуст, и это правильно.** Проверьте `content/catalog.json`:
   `products: []`. Пока владелец не подтвердил цены, их публиковать нельзя.
3. **Разрешение получено.** Живая публикация создаёт реальные посты в
   Instagram. Её запускают только с явного согласия владельца магазина.

Затем: Run workflow → `mode: publish` → `confirm: PUBLISH`.
Но пока включён замок расписания (см. ниже), этот запуск тоже останется dry run.

### Замок расписания

Пока переменная репозитория `RIZHIYKOT_SCHEDULE_ARMED` не равна `yes`, ни cron,
ни ручной запуск не создают реальных постов: шаг выбора режима выставляет
`live=false` и пишет в лог, что замок закрыт. Расписание при этом работает как
dry run — видно, какие слоты и сценарии были бы взяты.

Снятие — строго после проверок из раздела 5:

1. Settings → Secrets and variables → Actions → Variables → New repository
   variable: `RIZHIYKOT_SCHEDULE_ARMED` = `yes`
   (или `gh variable set RIZHIYKOT_SCHEDULE_ARMED --body yes`);
2. дождаться ближайшего cron **или** прогнать ручной `publish` + `PUBLISH`;
3. глазами проверить очередь Buffer, а не только лог.

Вернуть замок: поставить переменной другое значение или удалить её.

---

## 6. Что делать, если слот пропущен

| Ситуация | Что происходит |
|---|---|
| Утренний запуск упал | Вечерний (16:00) подхватит карусель 19:00 |
| Слот 12:00 пропущен | Не догоняется. Reel в 15:00 хуже, чем его отсутствие |
| Buffer недоступен | Прогон падает с ошибкой и уведомлением, слот остаётся пустым |
| Слот уже занят | Пропуск без ошибки, дубль не создаётся |

Планировать посты задним числом нельзя: Instagram покажет старую дату, и это
выглядит как сломанный аккаунт.

---

## 7. Частые ошибки

| Сообщение | Причина | Что делать |
|---|---|---|
| `refusing to publish: missing RIZHIYKOT_BUFFER_*` | не заданы секреты | добавить все три |
| `isolation check failed` | в окружении есть переменные DateFlow | проверить, какие секреты продублированы |
| `RIZHIYKOT_BUFFER_CHANNEL_ID looks like a placeholder` | оставили `default` или `0` | указать настоящий id канала |
| `buffer dry-run rejected the payload` | неверный формат ассетов | проверить, что карусель — массив изображений |
| `no valid scenes left` | сценарии не проходят валидацию | запустить `python -m rizhiykot.cli validate` |
