# My Head Analytics

Своя сквозная аналитика для нескольких проектов: **клик в Google Ads → заявка → продажа → выручка**.
Замена платным сервисам вроде HeadData: данные хранятся у вас, проектов можно подключать сколько угодно.

## Что умеет (этап 1)

- **Проекты.** У каждого свой сайт, свои рекламные кабинеты и своя статистика. На главной странице видны все проекты рядом.
- **Google Ads.** Подключение через «Войти через Google» (только чтение статистики). При первом подключении грузится история за 2 года, потом каждые 3 часа обновляются последние 7 дней, потому что Google уточняет расходы задним числом.
- **Код отслеживания.** Ставится через Google Tag Manager, программист не нужен. Он запоминает клик из рекламы (gclid и UTM-метки) на 90 дней и отправляет:
  - заявки со всех форм, где есть телефон или email;
  - клики по телефону, Telegram, Viber и WhatsApp;
  - бронирования и продажи (одна строка на странице «Спасибо» или через API).
- **Привязка заявки к кампании и ключевому слову**: по gclid (отчёт click_view Google Ads), по ID кампании в UTM-метке или по её названию.
- **Дашборд**: расход, клики, CTR, цена клика, заявки, цена заявки, конверсия, звонки и мессенджеры, продажи, выручка, ROAS. Есть график по дням, таблицы по кампаниям, источникам и ключевым словам, сравнение с прошлым периодом.
- **Заявки и продажи**: список с фильтрами. Можно менять статус (новая, целевая, продажа, отказ), вписывать сумму продажи и добавлять продажу по телефону вручную.
- **Telegram**: каждое утро отчёт за вчера и алерты: «потратили, а заявок нет», «цена заявки выросла на 50%».
- **API** для систем бронирования и CRM: `POST /api/v1/leads`. Описание открывается по адресу `/api/docs`.

## Как это устроено

```
Сайт (GTM-тег) ──► /api/v1/collect ─┐
Система бронирования ─► /api/v1/leads ┤──► PostgreSQL ──► Дашборд
Google Ads API (каждые 3 часа) ─────┘            └──► Отчёт в Telegram
```

Python (FastAPI), PostgreSQL, Docker. HTTPS-сертификат выпускается автоматически (Caddy).

---

## Запуск на сервере (примерно 30 минут)

### 1. Сервер и адрес

1. Арендуйте сервер с Ubuntu 24.04: Hetzner CX22 (около €5 в месяц) или DigitalOcean (около $6 в месяц).
2. У регистратора домена добавьте A-запись, например `analytics.dvabileta.com.ua`, с IP-адресом сервера.

### 2. Установка

Подключитесь к серверу по SSH и выполните:

```bash
curl -fsSL https://get.docker.com | sh
git clone https://github.com/pavelgeniy/my-head-analytics /opt/my-head-analytics
cd /opt/my-head-analytics
cp .env.example .env
nano .env        # заполните DOMAIN, BASE_URL, ADMIN_PASSWORD, SECRET_KEY, POSTGRES_PASSWORD
docker compose up -d --build
```

Откройте `https://ваш-домен` и войдите с паролем `ADMIN_PASSWORD`.

Ежедневная резервная копия базы: `crontab -e` и строка
`0 3 * * * cd /opt/my-head-analytics && ./deploy/backup.sh`

Обновление до новой версии: `git pull && docker compose up -d --build`

### 3. Вход через Google (один раз)

1. Откройте [Google Cloud Console](https://console.cloud.google.com/) и создайте проект, например `my-analytics`.
2. «APIs & Services» → «Library» → найдите **Google Ads API** и нажмите **Enable**.
3. «OAuth consent screen» (Google Auth Platform): тип **External**, укажите название и свой email. В «Audience» нажмите **Publish app**, чтобы статус стал «In production».
   Важно: в режиме «Testing» доступ слетает каждые 7 дней. Окно «Google не проверил это приложение» для своих аккаунтов нормально: нажмите «Дополнительно» → «Перейти».
4. «Credentials» → «Create credentials» → **OAuth client ID** → тип **Web application**.
   В «Authorized redirect URIs» добавьте `https://ваш-домен/google/callback`.
5. Скопируйте Client ID и Client secret в `.env` (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`) и выполните `docker compose up -d`.

### 4. Developer token Google Ads (один раз)

Без него Google Ads не отдаёт статистику через API.

1. Создайте **управляющий аккаунт (MCC)**: <https://ads.google.com/home/tools/manager-accounts/>.
2. В MCC: «Аккаунты» → «+» → «Связать существующий аккаунт», введите ID ваших кабинетов (например `570-353-8917`) и подтвердите приглашение в каждом кабинете.
3. В MCC: «Админ» → **«Центр API»**. Заполните форму и получите developer token.
4. Подайте заявку на уровень доступа **Basic** (форма там же). С уровнем «Test» API работает только с тестовыми кабинетами. Google обычно рассматривает заявку от нескольких дней до 3 недель. В заявке честно напишите: «внутренний инструмент для отчётности по своим кабинетам, только чтение».
5. Впишите токен в `.env` (`GOOGLE_ADS_DEVELOPER_TOKEN`), ID MCC без дефисов в `GOOGLE_ADS_LOGIN_CUSTOMER_ID` и выполните `docker compose up -d`.

### 5. Подключение проекта

1. На главной странице создайте проект: название, домен (`dvabileta.com.ua`), валюта.
2. «Настройки» → **«Войти через Google»** → **«Показать мои кабинеты»** → «Добавить» → **«Загрузить сейчас»**.
3. Скопируйте код отслеживания из настроек в **Google Tag Manager**: «Теги» → «Создать» → «Пользовательский HTML», триггер **All Pages**, затем «Отправить» (опубликовать).
4. Рекомендуется: в Google Ads → «Настройки аккаунта» → «Шаблон отслеживания» укажите
   `{lpurl}?utm_source=google&utm_medium=cpc&utm_campaign={campaignid}&utm_term={keyword}`.
   Тогда кампания и ключевое слово определяются сразу, не дожидаясь отчёта по кликам.
5. Бронирования и продажи: на странице успешного бронирования добавьте в GTM ещё один тег:
   ```html
   <script>mha('lead', 'booking', {external_id: '{{Номер брони}}', value: {{Сумма}}, phone: '{{Телефон}}'});</script>
   ```
   Если номер и сумму нельзя взять со страницы, отмечайте продажи вручную в разделе «Заявки и продажи».

### 6. Telegram (по желанию)

1. Напишите [@BotFather](https://t.me/BotFather) `/newbot` и получите токен.
2. Напишите своему боту любое сообщение и откройте `https://api.telegram.org/bot<ТОКЕН>/getUpdates`. Найдите `"chat":{"id": ...}`.
3. Заполните `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID` в `.env` и выполните `docker compose up -d`.
4. В настройках проекта задайте порог алерта «расход без заявок».

---

## API для продаж

```http
POST /api/v1/leads
X-Api-Key: sk_...           (секретный ключ из настроек проекта)
Content-Type: application/json

{"external_id": "A123", "kind": "booking", "visitor_id": "значение cookie mha_vid",
 "phone": "+380...", "value": 1500, "status": "sale"}
```

Повторный запрос с тем же `external_id` обновляет запись, например меняет статус или сумму.
Если `visitor_id` неизвестен, можно передать `gclid` или `utm_*`.

## Разработка

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
ADMIN_PASSWORD=dev SCHEDULER_ENABLED=0 uvicorn app.main:app --reload
pytest
```

## Дальше (этап 2)

AI-чат по своим данным, Meta Ads и TikTok Ads, мультиканальная атрибуция (первый, последний клик, ассисты), юнит-экономика, PDF-отчёты, коллтрекинг.
