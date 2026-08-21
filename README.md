# Alana Tech Task Treker

Не Jira, а доска в чате: кинул задачу, взял на себя, утром стендап, бот пингует просрок.

```
/add починить логин #auth p0 @ivan завтра 18:00
/board
/take 3
/my
```

Статусы: **бэклог** → **в работе** → **готово** (или **блок**).
Приоритет: `p0` / `p1` / `p2`. Теги: `#auth #backend`.

- `/board` — доска команды
- `/list @ivan` · `/list #auth` · `/list p0` · `/list doing`
- `/take 3` · `/doing 3` · `/block 3` · `/assign 3 @ivan`
- `/today` `/week` `/overdue`
- `/done 3` `/snooze 3 2ч` `/when 3 завтра 12:00`
- `/digest 09:00` — утренний стендап

Напоминает за час, в срок и каждый день, пока не закроете. Кнопки: **Взять**, **В работе**, **Готово**, **Блок**.
Часовой пояс по умолчанию: `Asia/Almaty`.

## 1. Создать бота

1. Открой [@BotFather](https://t.me/BotFather) → `/newbot`
2. Скопируй токен
3. Добавь бота в группу и напиши там `/start` или `/add тест завтра 10:00`

## 2. Локально (проверка)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

В `.env` поставь `TELEGRAM_BOT_TOKEN` и `POLLING=true`, затем:

```powershell
python -m bot.main
```

## 3. Деплой на Render

Нужен репозиторий на GitHub (этот проект) и аккаунт на [render.com](https://render.com).

1. **New → Web Service** → подключи репозиторий
2. Runtime: **Python**
3. Build: `pip install -r requirements.txt`
4. Start: `python -m bot.main`
5. Health Check Path: `/health`
6. Environment:

| Ключ | Значение |
|---|---|
| `TELEGRAM_BOT_TOKEN` | токен от BotFather |
| `TZ` | `Asia/Almaty` |
| `WEBHOOK_SECRET` | любой длинный случайный набор символов |

`WEBHOOK_URL` можно не задавать: Render сам даёт `RENDER_EXTERNAL_URL`.

После деплоя открой `https://<сервис>.onrender.com/health` — должно быть `ok`. Затем в группе снова напиши `/start`.

### Чтобы задачи не пропадали

На бесплатном диске Render файлы стираются при редеплое. В сервисе добавь **Disk**:

- Mount path: `/data`
- Env: `DATA_DIR=/data`

### Чтобы напоминания не засыпали

Бесплатный Web Service на Render засыпает без запросов. Варианты:

- план **Starter**, чтобы процесс не спал
- внешний ping на `/health` каждые 5–10 минут (например cron-job.org)

Без этого утренний дайджест и напоминания в срок могут не уйти, пока сервис спит.

## Примеры задач

```
/add починить логин #auth p0 @ivan завтра 18:00
/add релиз каждый понедельник 11:00
/add падает CI #ci p0
/take 3
/assign 4 @ivan
/board
```
