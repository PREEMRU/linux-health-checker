# Установка и деплой

[К README](../README.md) · [Настройки и диагностика](usage.md)

## Локальная установка на ВМ

Команды установки и первой проверки приведены в [быстром старте](../README.md#быстрый-старт-на-ubuntu).

Скрипт [install.sh](../deploy/install.sh) проверяет системный Python и работу systemd, создаёт пользователя `health-checker` и устанавливает первый релиз в `/opt/linux-health-checker/releases/`. При повторном запуске он использует текущий релиз и существующий `config.toml`. После копирования юнитов в `/etc/systemd/system/` установщик запускает сервис. Коды `1`, `2` и `3` считаются штатным результатом отчёта. Если сервис завершился с ошибкой, установщик показывает журнал этого запуска и прерывается. После успешного запуска он включает таймер и показывает отчёт и расписание. Первый запуск по таймеру происходит через минуту после его активации, дальнейшие — через пять минут после завершения сервиса.

## События при запуске по таймеру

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

Workflow [CI](../.github/workflows/ci.yaml) запускается при пуше. Задача деплоя выполняется только в `main` после успешного завершения задачи проверок. Группа `deploy-ubuntu-lab` разрешает только один активный деплой из Actions.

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

[update.py](../deploy/update.py) копирует пакет `linux_health_checker` в новый каталог внутри `releases/`, устанавливает его точку входа как `health.py` и атомарно заменяет ссылку `current`. По прежнему пути `/opt/linux-health-checker/health.py` systemd запускает небольшой скрипт, который один раз разрешает ссылку `current` и запускает конкретную версию. Поэтому уже запущенная проверка продолжает использовать свой каталог при переключении версии. При первом обновлении с однофайловой версии прежний скрипт сохраняется как отдельный релиз. Файл конфигурации создаётся при отсутствии и хранится рядом с `releases/`. Он общий для всех версий.

[Smoke-скрипт](../deploy/smoke_check.sh) читает journal до и после запуска smoke-сервиса. [Валидатор](../deploy/check_smoke_report.py) проверяет метрики, общий статус и соответствие списков сервисов и HTTP-проверок установленной конфигурации. При ошибке или таймауте обновлятор возвращает `current` на прежний релиз и повторяет smoke-проверку. Каталоги релизов сохраняются для диагностики и отката.

### Подготовка ВМ для CI/CD

После быстрого старта администратор вручную создаёт пользователя `deploy`, настраивает доступ по SSH через Tailscale и добавляет публичный ключ CI в `~deploy/.ssh/authorized_keys`. На ВМ каталоги `/opt/linux-health-checker` и `/opt/linux-health-checker/releases` должны быть доступны `deploy` на запись для установки релизов и переключения ссылки. Например, назначьте им группу `deploy` и режим `2775`. Если `releases` ещё отсутствует, его создаст первый деплой.

Для smoke-проверки администратор копирует [обычный сервис](../deploy/linux-health-checker.service) в отдельный юнит `/etc/systemd/system/linux-health-checker-smoke.service` и выполняет `sudo systemctl daemon-reload`. Оба юнита запускают `/opt/linux-health-checker/health.py` через `/usr/bin/python3` от пользователя `health-checker` и принимают коды выхода `1`, `2` и `3` как штатный результат отчёта. Smoke-юнит запускается по запросу из скрипта деплоя.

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
