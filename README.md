# Школа кураторов НИУ МГСУ

Панель организатора и личные кабинеты учеников и наставников. Приложение использует FastAPI,
шаблоны Jinja2 и PostgreSQL. В базе хранятся профили, команды, расписание, посещаемость, тесты,
серии, данные для входа и очередь писем.

## Локальный запуск

Подготовьте Python 3.11 или 3.12 и PostgreSQL. Создайте пустую локальную базу `school_demo`
и отдельного пользователя PostgreSQL с правами владельца этой базы.

В PowerShell из папки проекта выполните:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32)); print(secrets.token_urlsafe(32))"
```

Для установленного Python 3.11 используйте `py -3.11`. Под Linux и macOS создайте окружение
командой `python3 -m venv .venv` и запускайте Python через `.venv/bin/python`.
Скопируйте шаблон только при первом запуске. В `.env` укажите свою строку `DATABASE_URL`
в формате `postgresql+asyncpg://...`. Впишите первый сгенерированный ключ в `SECRET_KEY`,
второй — в `ADMIN_TOKEN` для входа организатора.

```powershell
.\.venv\Scripts\python.exe -m app.migrate
.\.venv\Scripts\python.exe -m app.seed_demo
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

`app.migrate` создаёт два учебных блока. `app.seed_demo` выполняется один раз для пустой локальной базы
и добавляет команды, занятия, один домашний тест и демо-аккаунты. Пароль выводится в терминале после заполнения.
Для базы с существующими данными достаточно миграции.

- Ученик входит как `student@example.org`, наставник — как `mentor@example.org`.
- Организатор использует значение `ADMIN_TOKEN` в разделе «Вход организатора по токену».
- Страница входа открывается по адресу `http://localhost:8000/login`.
- Для проверки регистрации и восстановления по почте запустите Mailpit с SMTP-портом `1025`.
  Почтовый интерфейс Mailpit по умолчанию доступен на `http://localhost:8025`.

Для проверки кода установите зависимости из `requirements-dev.txt`, задайте
`SCHOOL_TEST_DATABASE_URL` для отдельной тестовой PostgreSQL и запустите
`python -m unittest discover -s tests -v`. Учётная запись PostgreSQL должна иметь право создавать
схемы в тестовой базе. Тесты сами создают отдельную схему для каждого сценария и удаляют её после проверки.

## Структура проекта

| Где | Что находится |
| --- | --- |
| `app/models.py`, `app/migrate.py` | Схема PostgreSQL и миграции |
| `app/routes/academy.py`, `app/services/academy.py` | Расписание, посещаемость, домашние тесты, серии и рейтинг |
| `app/routes/accounts.py`, `app/services/mail.py` | Регистрация, подтверждение почты, восстановление и очередь писем |
| `app/routes/telegram.py`, `app/services/telegram.py`, `app/services/telegram_login.py` | Привязка, восстановление, отвязка и официальный вход Telegram |
| `app/templates/`, `tests/test_school.py` | HTML-интерфейс и интеграционные проверки |

## Кабинет, посещаемость и серии

Ученик регистрируется на `/register`, а обладатели существующих аккаунтов входят на `/login`.
Регистрация создаёт роль ученика. Для наставников используются существующие аккаунты с ролью `mentor`
и привязки групп из `mentor_group`. Кабинет ученика и наставника доступен на `/account`.
Группы учеников берутся из `student_group`. На странице `/students/` организатор может нажать «Добавить команду»
и указать название и блок. Нажатие на команды в строке ученика открывает форму изменения института и распределения.

Организатор на странице `/academy/schedule` назначает наставников, задаёт время окончания каждого занятия
и срок сдачи теста для конкретной группы. Наставника также можно выбрать при создании команды.
В интерфейсе используется московское время. Наставник видит состав назначенной группы до настройки расписания и после окончания занятия
может выставить и исправить целые неотрицательные баллы ученикам своих групп. Ноль означает отсутствие.
Старые значения `day1`–`day3` относятся к первым трём занятиям блока по ID и учитываются после настройки расписания.

Серия считает последовательные выполненные занятия в блоках 1 и 2. Для одного шага нужны присутствие
и сдача домашнего теста до срока включительно, если к занятию есть вопросы. Результат теста на серию не влияет.
Занятия обоих блоков учитываются по времени окончания. Будущие занятия и занятия без даты
не задерживают зачёт уже прошедших. Невыставленная посещаемость сама по себе не обрывает серию.
При переводе в другую команду сайт сохраняет даты прошедших занятий и сроки их тестов.
После пропуска ученик может восстановить последний невосстановленный шаг. Одно восстановление покрывает одно занятие,
а лимит в три попытки общий для обоих блоков. Рейтинг сортирует по текущей длине серии.

| API | Доступ |
| --- | --- |
| `GET /api/streak/me`, `POST /api/streak/restore/{lesson_id}` | Ученик, для собственной серии |
| `GET /api/streak/ranking` | Пользователи с подтверждённой почтой |
| `GET /api/lessons/{lesson_id}/test`, `PUT /api/lessons/{lesson_id}/test` | Ученик своей группы после занятия |
| `PUT /api/mentor/groups/{group_id}/lessons/{lesson_id}/attendance/{student_id}` | Наставник своей группы |
| `PUT /api/academy/groups/{group_id}/lessons/{lesson_id}/schedule` | Организатор |

Изменяющие API принимают токен из поля `csrf` в HTML-форме кабинета через заголовок `X-CSRF-Token`.
Старый рейтинг `/student-rating`, выгрузки и карточки с баллами доступны организаторам.

## Настройка на сервере

В существующем `.env` сохраните `DATABASE_URL`, `SECRET_KEY` и `ADMIN_TOKEN`. Добавьте настройки своего сайта,
почтового сервера и Telegram-бота. Для развёртывания используйте HTTPS.

```dotenv
PUBLIC_BASE_URL=https://curatorschool.ru
SESSION_HTTPS_ONLY=true
SMTP_HOST=smtp.example.org
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USERNAME=
SMTP_PASSWORD=
MAIL_FROM=
TELEGRAM_BOT_USERNAME=CuratorSchoolLoginBot
TELEGRAM_BOT_TOKEN=
TELEGRAM_WEBHOOK_SECRET=
TELEGRAM_LOGIN_CLIENT_ID=
TELEGRAM_LOGIN_CLIENT_SECRET=
```

Для режима SMTP с TLS при соединении укажите `SMTP_SECURITY=ssl` и порт провайдера (обычно 465).
Для локальной разработки по HTTP с `PUBLIC_BASE_URL=http://localhost:8000` задайте `SESSION_HTTPS_ONLY=false`.
Письма с подтверждением адреса, ссылкой на смену пароля и уведомлением о смене сохраняются
в очереди PostgreSQL. При временном сбое SMTP приложение повторяет отправку.
Ссылки подтверждения действуют 24 часа, ссылки сброса пароля — 30 минут.
Повторный запрос письма после минутного интервала заменяет предыдущую ссылку того же назначения.

Перед запуском новой версии сделайте резервную копию PostgreSQL и примените миграцию. Повторный запуск миграции безопасен.
Если найдены адреса, различающиеся только регистром, сначала разберите дубликаты вручную.
У существующих учётных записей без отметки о подтверждении сайт запросит его при первом входе после обновления.

Docker Compose ожидает существующую PostgreSQL и внешнюю сеть `web`, через которую reverse proxy
подключается к контейнеру. Укажите адрес или подсеть доверенного reverse proxy в `FORWARDED_ALLOW_IPS`
и передавайте `X-Forwarded-Proto` и `X-Forwarded-For`. Для запуска вне Docker задайте
`FORWARDED_ALLOW_IPS` в окружении процесса Uvicorn, если используете reverse proxy.

```sh
docker compose build web
docker compose run --rm --no-deps web python -m app.migrate
docker compose up -d web
```

Для запуска вне Docker выполните `python -m app.migrate`, затем `uvicorn app.main:app`.

Учебные данные для реального развёртывания берутся из действующей PostgreSQL или её резервной копии.
Справочник занятий и вопросов хранится в `lessons` и `lesson_tests`. В панели организатора
настраиваются команды, наставники, даты занятий и сроки сдачи тестов.

В GitHub передаются исходники, шаблон `.env.example` и тесты. Рабочий `.env`, файлы PostgreSQL,
резервные копии, выгрузки и журналы храните отдельно. Для передачи доступа используйте свой менеджер секретов
или панель хостинга. Для почтовых проверок и демо используйте отдельную базу.

### Развёртывание с собственной PostgreSQL и HTTPS

Для нового Linux-сервера с Docker Compose приготовлен `compose.production.yml` с PostgreSQL 17. В нём Caddy принимает
соединения на портах 80 и 443 и проксирует приложение. PostgreSQL доступна контейнеру приложения по
внутренней сети. Данные PostgreSQL и сертификаты Caddy хранятся в именованных томах.

1. После получения сервера направьте DNS-записи домена на его публичный адрес и откройте входящие
   TCP-порты 80 и 443. Запись AAAA нужна только при настроенном IPv6 на сервере.
2. Передайте на сервер исходники и заполните закрытый `.env.production` по шаблону `.env.production.example`.
   Для `POSTGRES_PASSWORD`, `SECRET_KEY`, `ADMIN_TOKEN` и `TELEGRAM_WEBHOOK_SECRET` используйте отдельные
   значения, сгенерированные через `secrets.token_urlsafe(32)`. Укажите SMTP и данные Telegram из BotFather.
   При обновлении существующего развёртывания сохраните действующие секреты и заранее сделайте резервную копию.
3. В оболочке Linux из каталога проекта выполните:

```bash
docker compose --env-file .env.production -f compose.production.yml up -d --wait postgres
docker compose --env-file .env.production -f compose.production.yml build web
docker compose --env-file .env.production -f compose.production.yml run --rm --no-deps web python -m app.migrate
docker compose --env-file .env.production -f compose.production.yml up -d --wait
```

Для существующей установки остановите старое приложение перед изменением схемы. Сохраните резервную
копию закрыто, отдельно от исходников. Команда для копии PostgreSQL в Linux:

```bash
docker compose --env-file .env.production -f compose.production.yml exec -T postgres pg_dump -U school -d school -Fc > school.dump
```

После запуска `https://curatorschool.ru/healthz` должен вернуть HTTP 200 и `{"status":"ok"}`.
Затем проверьте реальную доставку первого письма и зарегистрируйте Telegram webhook для привязки и восстановления:

```bash
docker compose --env-file .env.production -f compose.production.yml exec web python -m app.telegram_webhook --apply
```

Проверьте официальный вход Telegram отдельно по настройкам Login Widget ниже. Учебные данные для
боевого запуска возьмите из согласованной базы или подготовленной программы. Демоданные предназначены для локальной проверки.

GitHub Actions запускает интеграционные тесты на отдельной PostgreSQL после отправки изменений в репозиторий.
Серверные секреты для этой проверки не требуются.

## Подключение Telegram

### Локально, без публичного HTTPS

Для локальной проверки укажите в настройках запуска со своей локальной PostgreSQL:

```dotenv
PUBLIC_BASE_URL=http://localhost:8000
SESSION_HTTPS_ONLY=false
TELEGRAM_TRANSPORT=polling
TELEGRAM_BOT_USERNAME=CuratorSchoolLoginBot
TELEGRAM_BOT_TOKEN=
```

Вставьте токен из BotFather в `TELEGRAM_BOT_TOKEN`, примените миграцию и запустите один экземпляр
приложения с `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`.
Сайт сам читает сообщения бота через Bot API. Ему нужен исходящий доступ к `api.telegram.org`.
Для локального режима секрет webhook не нужен. Если у бота уже зарегистрирован webhook,
приём сообщений остановится с пояснением в журнале. Он сохранит существующую настройку бота.
[Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

На `http://localhost:8000/login` войдите с паролем, выберите «Привязать Telegram» в кабинете
и нажмите «Запустить» у бота. Вернитесь на открытую страницу, проверьте показанный аккаунт
и подтвердите привязку. Для восстановления нужен код из шести цифр.
Проверьте отвязку в кабинете с текущим паролем. Открывайте бота со страницы нужного действия,
чтобы в Telegram передался одноразовый запрос.

### Привязка и восстановление на сервере через webhook

1. Для `curatorschool.ru` используйте [@CuratorSchoolLoginBot](https://t.me/CuratorSchoolLoginBot). Укажите имя бота без `@` и токен из [@BotFather](https://t.me/BotFather) в серверных
   `TELEGRAM_BOT_USERNAME` и `TELEGRAM_BOT_TOKEN`, а также задайте `TELEGRAM_TRANSPORT=webhook`. Сгенерируйте отдельный `TELEGRAM_WEBHOOK_SECRET`
   командой `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Храните оба секрета в серверном `.env`.
2. Примените миграцию и перезапустите приложение с обновлёнными настройками. HTTPS на домене
   должен передавать POST-запросы на `https://curatorschool.ru/account/telegram/webhook` в FastAPI вместе
   с заголовком `X-Telegram-Bot-Api-Secret-Token`.
3. Зарегистрируйте адрес в Telegram командой `python -m app.telegram_webhook --apply`.
   Команда проверяет имя бота и ответ сайта, затем регистрирует приём сообщений. Если для бота уже указан
   webhook на другом адресе, команда остановится. Для проверки статуса запустите ту же команду без `--apply`.
   Для Docker используйте `docker compose exec web python -m app.telegram_webhook --apply`.
   [Документация Telegram Bot API](https://core.telegram.org/bots/api#setwebhook)
4. Войдите на сайт и откройте «Привязать Telegram» в личном кабинете. Откройте бота, нажмите «Запустить»
   и подтвердите показанный Telegram-аккаунт на открытой странице. Для восстановления нужен код из шести цифр,
   для отвязки — текущий пароль.

### Официальный вход на сайт через Telegram

1. В [@BotFather](https://t.me/BotFather) откройте настройки `@CuratorSchoolLoginBot` и раздел **Login Widget**.
   В **Allowed URLs** добавьте `https://curatorschool.ru` и точный адрес возврата
   `https://curatorschool.ru/account/telegram/login/callback`. Оставьте алгоритм подписи `RS256`.
2. Запишите выданные в этом разделе **Client ID** и **Client Secret** в серверные
   `TELEGRAM_LOGIN_CLIENT_ID` и `TELEGRAM_LOGIN_CLIENT_SECRET` и перезапустите сайт с обновлённым кодом
   и зависимостями. При рабочем HTTPS кнопка «Войти через Telegram» будет открывать страницу авторизации
   Telegram, которая вернёт пользователя на сайт после подтверждения.
3. Проверьте вход для существующей учётной записи с привязанным Telegram. Сайт находит профиль по
   подтверждённому Telegram ID. Для этой проверки не требуется запускать команду `setWebhook`.

Обычный локальный запуск по HTTP подходит для привязки и восстановления через бота. Официальный вход
использует зарегистрированный HTTPS-адрес. [Документация Telegram Login](https://core.telegram.org/bots/telegram-login#registering-your-allowed-urls)


