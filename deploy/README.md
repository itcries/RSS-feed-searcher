# ContentFetch на сервері

Після налаштування кожна зміна, відправлена на GitHub (гілка `main`), автоматично перевіряється
тестами і встановлюється на сервер (GitHub Actions → `.github/workflows/deploy.yml`).

## Що потрібно

- VPS з Ubuntu 22.04/24.04, **мінімум 4 ГБ RAM** (локальна модель для кластерів і посилань),
  20+ ГБ диска. Наприклад Hetzner CX22 / CPX21 або DigitalOcean 4 GB (~5–25 € на місяць).
- Доступ root по SSH (провайдер надсилає IP і пароль після створення сервера).
- Необовʼязково: піддомен, напр. `app.moyepravo.com.ua`, з A-записом на IP сервера — тоді буде
  HTTPS-сертифікат автоматично. Без домену застосунок працює за адресою `http://IP`.

## Встановлення (один раз, ~15 хвилин)

1. Підключіться до сервера з Терміналу Mac: `ssh root@IP_СЕРВЕРА`
2. Виконайте:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/itcries/RSS-feed-searcher/main/deploy/server-setup.sh | bash
   ```
   Скрипт спитає домен (можна пропустити), логін і пароль для входу в застосунок.
3. Наприкінці він покаже три значення. На GitHub: репозиторій → **Settings → Secrets and
   variables → Actions → New repository secret** — додайте `DEPLOY_HOST`, `DEPLOY_USER`,
   `DEPLOY_SSH_KEY`.
4. Відкрийте застосунок, увійдіть, у **Settings** вставте Claude API-ключ.

## Як працює

- `app` — Streamlit (сторінки), `worker` — фонові завдання, `searxng` — пошук, `caddy` — HTTPS і
  пароль. Дані (база, налаштування, `.env` з ключами) — у Docker-томі `data`, оновлення їх не
  стирають.
- `config.yaml` з репозиторію копіюється лише при першому запуску; далі налаштування сервера
  змінюються на його сторінці Settings.
- Якщо репозиторій стане приватним, серверу потрібен deploy key для `git fetch`.

## Корисні команди на сервері

```bash
cd /opt/contentfetch
docker compose -f docker-compose.prod.yml ps        # що запущено
docker compose -f docker-compose.prod.yml logs -f app   # журнал
docker compose -f docker-compose.prod.yml restart   # перезапуск
```
