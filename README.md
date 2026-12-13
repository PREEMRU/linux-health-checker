# Linux Health Checker

[![CI](https://github.com/PREEMRU/linux-health-checker/actions/workflows/ci.yaml/badge.svg?branch=main)](https://github.com/PREEMRU/linux-health-checker/actions/workflows/ci.yaml?query=branch%3Amain)

Linux Health Checker показывает время работы сервера, среднюю нагрузку, загрузку CPU, использование RAM, диска, swap и inode. Он проверяет выбранные юниты systemd и доступность HTTP-сервисов. Таймер systemd запускает проверку, а отчёт попадает в journal. GitHub Actions запускает тесты и линтер, а после успешных проверок в `main` доставляет обновление на ВМ и проверяет его через smoke-сервис.

## Быстрый старт на Ubuntu

Нужна ВМ на Ubuntu с systemd, системным Python 3.11 или новее и пользователем с доступом к `sudo`. Для состояния `ssh.service: ACTIVE` служба `ssh.service` должна быть активна.

На ВМ выполните команды под своим пользователем с доступом к `sudo`.

```bash
sudo apt update
sudo apt install -y git python3
git clone https://github.com/PREEMRU/linux-health-checker.git
cd linux-health-checker
sudo bash deploy/install.sh
```

Скрипт [install.sh](deploy/install.sh) создаёт системного пользователя `health-checker`, если его ещё нет, и устанавливает первый релиз в `/opt/linux-health-checker/releases/` и создаёт ссылки `current` и `health.py`. Он копирует обычный сервис и таймер в `/etc/systemd/system/`, перечитывает конфигурацию systemd и включает таймер сразу. Таймер настроен на первый запуск через минуту после загрузки и дальнейшие запуски через пять минут после завершения сервиса.

Проверьте таймер и журнал. Команда `systemctl start` позволяет получить отчёт сразу.

```bash
systemctl list-timers --all linux-health-checker.timer
sudo systemctl start linux-health-checker.service
sudo journalctl -u linux-health-checker.service -b -n 30 --no-pager -o cat
```

Пример формата отчёта в журнале.

```text
=== SERVER HEALTH REPORT ===
    Hostname: ubuntu-lab
    Uptime: 3d 12h 45m
    Load: 0.21 0.35 0.42
    CPU:    2.41% [OK]
    RAM:    28.63% [OK]
    Disk:   17.42% [OK]
    Swap:   0.0% [OK]
    Inodes: 13.5% [OK]
=== SERVICES ===
    ssh.service: ACTIVE
=== OVERALL ===
    Status: OK
```

## Локальная разработка

Для разработки нужны Linux, `make`, `uv` и Python 3.14 или новее по [pyproject.toml](pyproject.toml). Выполняйте команды из корня репозитория.

```bash
uv sync --locked
uv run health.py --warning 80 --critical 90
make test
make coverage
make lint
```

`make test` запускает pytest, `make coverage` требует как минимум 90% общего покрытия `health.py`, пакета `checker/` и Python-кода в `deploy/`, а `make lint` запускает Ruff. Тесты проверяют расчёт метрик, пороги и запись отчёта, формат smoke-отчёта и откат при сбое или таймауте.

## Настройки

При каждом запуске checker читает [config.toml](config.toml). В установленном релизе ссылка `config.toml` ведёт к настройкам вне каталога версии. В репозитории файл лежит в корне, после установки на ВМ — в `/opt/linux-health-checker/config.toml`. После правки пороги применятся при следующем запуске checker, в том числе по таймеру.

Секции `cpu`, `ram`, `disk`, `swap` и `inodes` задают пороги `warning` и `critical` в процентах. Диск и inode проверяются для файловой системы по пути `disk.path`. При отсутствии swap его использование считается равным 0%. Load Average за 1, 5 и 15 минут и время работы выводятся для справки.

В `[services]` добавьте имя юнита в кавычках. Значение `true` включает проверку, `false` скрывает её и исключает из общего статуса. Чтобы отключить все службы, оставьте секцию пустой. Старый формат `[ssh]` с ключом `unit` поддерживается отдельно. Если обе секции отсутствуют, проверяется `ssh.service`.

```toml
[services]
"ssh.service" = true
"nginx.service" = true
"docker.service" = false

[http]
timeout = 3

[http.urls]
"Google" = "https://www.google.com/generate_204"
# "Мой API" = "http://127.0.0.1:8080/health"
```

По умолчанию checker проверяет доступность Google по HTTPS. Обычный ответ — `204`. Если запрос завершится ошибкой, проверка получит статус `DOWN` и повлияет на общий статус сервера. Причиной может быть блокировка конкретного адреса или сбой DNS.

В отчёте, JSON и событиях используется имя слева от `=`. Для отключения проверки закомментируйте её строку. Пустая секция `[http.urls]` отключает все HTTP-проверки. Checker отправляет GET без перехода по редиректам. Ответы 200–399 дают `UP`, остальные коды и ошибки соединения дают `DOWN`. Таймаут сетевых операций задаётся в секундах, от значения больше нуля до 10. Указывайте URL без учётных данных, строки запроса и фрагмента. Старый список `urls = ["https://example.com"]` в секции `[http]` тоже поддерживается. В этом формате именем служит сам URL.

Общий статус определяется максимальным кодом проверок. Коды 0–3 соответствуют `OK`, `WARNING`, `CRITICAL` и `UNKNOWN`. Остановленный сервис или недоступный HTTP дают код 2, ошибка получения статуса systemd даёт 3. При включении нового юнита его первый результат становится исходным состоянием.

`report.format` выбирает `text` или `json`. Отслеживание событий включается через `state.track_status`. Другой файл можно указать через `--config`. Флаги `--warning` и `--critical` переопределяют пороги для всех пяти процентных метрик.

Файл обязателен. Если он отсутствует или содержит ошибку, checker выводит причину и завершает запуск с кодом `4`. Первая установка или первый деплой добавляет стандартный файл. Последующие обновления сохраняют настройки на ВМ.

Для просмотра вручную есть `uv run health.py --format pretty`. Он показывает общий статус в заголовке, группирует проверки и выносит проблемные в отдельный блок. Цвета включаются в терминале и отключаются переменной `NO_COLOR`. Для `report.format` в TOML используются форматы `text` и `json`.

## Диагностика HTTP

Для отдельной проверки укажите её имя из `[http.urls]`.

```bash
uv run health.py --diagnose "Google"
uv run health.py --diagnose "Google" --format json
```

Checker показывает разрешение имени, подключение TCP, проверку сертификата TLS для HTTPS и ответ на GET. Для обычного HTTP этап TLS помечается как `SKIP`. DNS использует системный резолвер. Параметр `http.timeout` ограничивает попытки TCP и задаёт таймаут для операций TLS и HTTP. Коды 200–399 дают `UP` и код выхода 0. Сбой подключения или другой HTTP-код даёт `DOWN` и код выхода 2. Диагностика запускает только выбранную проверку и не пишет историю статусов.

## Диагностика диска

```bash
uv run health.py --diagnose disk
uv run health.py --diagnose-disk --format pretty
uv run health.py --diagnose-disk --format json
```

Команда показывает занятое и доступное место, использование inode, пять крупнейших каталогов первого уровня и пять крупнейших файлов. Общие показатели относятся ко всей файловой системе, а поиск файлов выполняется только внутри `disk.path`. Рейтинг использует выделенные на диске блоки, поэтому разреженные файлы учитываются по фактически занятому месту. Символические ссылки и другие файловые системы пропускаются. Несколько жёстких ссылок на обычный файл считаются один раз.

Обход проверяет лимиты в 5 секунд и 100 000 записей между операциями файловой системы. Если достигнут лимит или встречаются ошибки чтения, отчёт помечен как частичный. Диагностика печатает результат в text/pretty или JSON, а код выхода определяется худшим статусом диска и inode. Если настроена HTTP-проверка с именем `disk`, используйте `--diagnose-disk` для диска.

## Диагностика RAM

```bash
uv run health.py --diagnose ram --format pretty
uv run health.py --diagnose-ram --format json
```

Сводка RAM и swap читается из `/proc/meminfo` и использует пороги `[ram]` и `[swap]`. Код выхода определяется худшим из двух статусов. Если swap не настроен, его использование равно 0%.

Checker показывает до десяти процессов с наибольшим RSS по `/proc/<pid>/status`. RSS может включать общие страницы, поэтому складывать значения для оценки общей занятой RAM нельзя. Список охватывает PID, видимые текущему пользователю. Ошибки чтения и превышение лимита в 5 секунд отмечаются как частичный обход. Исчезнувшие процессы и PID без RSS считаются отдельно. Если есть HTTP-проверка с именем `ram`, команда `--diagnose ram` проверяет её, а для памяти используется `--diagnose-ram`.

## Диагностика CPU

```bash
uv run health.py --diagnose cpu --format pretty
uv run health.py --diagnose-cpu --format json
```

Checker делает два снимка счётчиков с паузой в одну секунду. Общая загрузка берётся из `/proc/stat` и сравнивается с порогами `[cpu]`. Список процессов строится по приросту времени CPU из `/proc/<pid>/stat`. Для процесса 100% соответствует одному логическому CPU. Многопоточный процесс может занять больше 100%. В рейтинг попадают до десяти процессов, которые были видны в обоих снимках и использовали CPU за интервал.

Если часть записей недоступна или поиск процессов достигает лимита времени, список помечается как частичный. Если настроена HTTP-проверка с именем `cpu`, команда `--diagnose cpu` проверяет её, а для процессора используется `--diagnose-cpu`.

## События при смене состояния

Для ручных запусков включите отслеживание статусов.

```bash
uv run health.py --track-status
```

Файл состояния создаётся автоматически в `${XDG_STATE_HOME}/linux-health-checker/status.json` или, если `XDG_STATE_HOME` не задан, в `~/.local/state/linux-health-checker/status.json`. Явный `--state-file` или путь из `LINUX_HEALTH_CHECKER_STATE_FILE` имеет приоритет над автоматическим выбором.

Чтобы проверить смену статусов с другими порогами, можно создать отдельную историю.

```bash
state_dir=$(mktemp -d)
uv run health.py --format json --state-file "$state_dir/status.json"
uv run health.py --format json --state-file "$state_dir/status.json" --warning 0 --critical 1
uv run health.py --format json --state-file "$state_dir/status.json"
```

Первый запуск сохраняет исходные статусы метрик, сервисов и HTTP-проверок. Каждый следующий запуск пишет по одному JSON-событию в stderr для изменившегося статуса. Например, изменение `OK → CRITICAL` означает проблему, а `CRITICAL → OK` — восстановление. Повтор того же статуса события не создаёт. Отчёт по-прежнему выводится в stdout. Коды `0–3` отражают состояние ВМ, код `4` означает ошибку чтения или записи состояния.

Чтобы включить события для таймера, выполните `sudo systemctl edit linux-health-checker.service` и добавьте настройки ниже. systemd создаст каталог состояния с доступом для пользователя `health-checker`.

```ini
[Service]
StateDirectory=linux-health-checker
StateDirectoryMode=0750
Environment=LINUX_HEALTH_CHECKER_STATE_FILE=/var/lib/linux-health-checker/status.json
```

Для таймера достаточно этой настройки. Если включить `state.track_status` в общем файле на ВМ, отслеживание включится и для smoke-юнита. В этом случае задайте для `linux-health-checker-smoke.service` свой `StateDirectory` и свой путь к файлу состояния, чтобы оба запуска могли писать в свои каталоги.

Проверить события после очередных запусков таймера можно через journal.

```bash
sudo journalctl -u linux-health-checker.service -b -o cat --grep '"event": "status_change"'
```

## Как устроен деплой

Workflow [CI](.github/workflows/ci.yaml) запускается при пуше. Задача деплоя выполняется только в `main` после успешного завершения задачи проверок. Группа `deploy-ubuntu-lab` разрешает только один активный деплой из Actions.

```mermaid
flowchart TD
    push["Пуш в main"] --> ci["Тесты с покрытием и Ruff"]
    ci --> artifact["Архив и SHA256SUMS"]
    artifact --> transfer["Проверка SHA-256 на раннере → SCP по SSH через Tailscale"]
    transfer --> update["Проверка SHA-256 на ВМ → распаковка → update.py"]
    update --> smoke{"Smoke-проверка"}
    smoke -->|Прошла| done["Новая версия установлена"]
    smoke -->|Ошибка| rollback["Переключение current на прежний релиз и повторная smoke-проверка"]
```

После сборки CI записывает SHA-256 архива `linux-health-checker.tar.gz` в `SHA256SUMS`. Задача деплоя сверяет сумму на раннере перед отправкой и на ВМ перед распаковкой. Раннер подключается к Tailscale, проверяет ключ SSH-хоста по `known_hosts` и передаёт оба файла через SCP во временный каталог пользователя `deploy`.

[update.py](deploy/update.py) копирует `health.py` и пакет `checker/` в новый каталог внутри `releases/` и атомарно заменяет ссылку `current`. По прежнему пути `/opt/linux-health-checker/health.py` systemd запускает небольшой скрипт, который один раз разрешает ссылку `current` и запускает конкретную версию. Поэтому уже запущенная проверка продолжает использовать свой каталог при переключении версии. При первом обновлении с однофайловой версии прежний скрипт сохраняется как отдельный релиз. Файл конфигурации создаётся при отсутствии и хранится рядом с `releases/`. Он общий для всех версий.

[Smoke-скрипт](deploy/smoke_check.sh) читает journal до и после запуска smoke-сервиса. [Валидатор](deploy/check_smoke_report.py) проверяет метрики, общий статус и соответствие списков сервисов и HTTP-проверок установленной конфигурации. При ошибке или таймауте обновлятор возвращает `current` на прежний релиз и повторяет smoke-проверку. Каталоги релизов сохраняются для диагностики и отката.

### Подготовка ВМ для CI/CD

После быстрого старта администратор вручную создаёт пользователя `deploy`, настраивает доступ по SSH через Tailscale и добавляет публичный ключ CI в `~deploy/.ssh/authorized_keys`. На ВМ каталоги `/opt/linux-health-checker` и `/opt/linux-health-checker/releases` должны быть доступны `deploy` на запись для установки релизов и переключения ссылки. Например, назначьте им группу `deploy` и режим `2775`. Если `releases` ещё отсутствует, его создаст первый деплой.

Для smoke-проверки администратор копирует [обычный сервис](deploy/linux-health-checker.service) в отдельный юнит `/etc/systemd/system/linux-health-checker-smoke.service` и выполняет `sudo systemctl daemon-reload`. Оба юнита запускают `/opt/linux-health-checker/health.py` через `/usr/bin/python3` от пользователя `health-checker` и принимают коды выхода `1`, `2` и `3` как штатный результат отчёта. Smoke-юнит запускается по запросу из скрипта деплоя.

Для уже установленного smoke-юнита добавьте `TimeoutStartSec=30s` в секцию `[Service]` и выполните `sudo systemctl daemon-reload`. Это ограничивает время работы самого сервиса до таймаута обновлятора. Smoke-проверка принимает текстовый и JSON-отчёт.

Через `sudo visudo -f /etc/sudoers.d/linux-health-checker` администратор разрешает `deploy` выполнять без пароля две команды из smoke-скрипта.

```sudoers
deploy ALL=(root) NOPASSWD: /usr/bin/systemctl start linux-health-checker-smoke.service
deploy ALL=(root) NOPASSWD: /usr/bin/journalctl -u linux-health-checker-smoke.service -b -n 100 -o json --no-pager
```

### Настройки GitHub Actions

| Тип | Имя | Назначение |
| --- | --- | --- |
| Переменная | `DEPLOY_HOST` | Имя или адрес ВМ, доступной через Tailscale |
| Переменная | `DEPLOY_KNOWN_HOSTS` | Запись с публичным ключом SSH-хоста для `known_hosts` |
| Секрет | `DEPLOY_SSH_KEY` | Приватный SSH-ключ для входа под `deploy` |
| Секрет | `TAILSCALE_AUTHKEY` | Ключ подключения раннера к Tailscale |

## Что я проверил на ВМ

1. **Обычный деплой.** Запустил деплой через GitHub Actions. После обновления smoke-проверка на ВМ прошла.
2. **Откат.** Отдельно запустил `update.py` вручную на `ubuntu-lab` под пользователем `deploy`. Из отчёта тестовой версии убрал строку `SSH:`. Первая smoke-проверка завершилась ошибкой `Missing report field: SSH:`. Обновлятор восстановил предыдущий `health.py`, повторная smoke-проверка прошла, а SHA-256 установленного файла совпал с исходным. Обновлятор вернул код `1`, чтобы сообщить о провале обновления.
