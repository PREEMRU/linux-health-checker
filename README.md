# Linux Health Checker

[![CI](https://github.com/PREEMRU/linux-health-checker/actions/workflows/ci.yaml/badge.svg?branch=main)](https://github.com/PREEMRU/linux-health-checker/actions/workflows/ci.yaml?query=branch%3Amain)

Linux Health Checker показывает время работы сервера, среднюю нагрузку, загрузку CPU, использование RAM, диска, swap и inode. Он проверяет выбранные юниты systemd и доступность HTTP-сервисов. Утилита выводит отчёт в терминал или journal и поддерживает диагностику CPU, RAM, диска и HTTP.

## Быстрый запуск в Docker

На Linux x86-64 с установленным Docker выполните одну команду. Docker скачает готовый образ и выведет отчёт.

```bash
docker run --rm ghcr.io/preemru/linux-health-checker:1.0.0 --format pretty
```

Для постоянного мониторинга запустите контейнер в фоне. Первая проверка начнётся сразу, пауза между проверками составит 5 минут.

```bash
docker run -d --name lhc --restart unless-stopped \
  ghcr.io/preemru/linux-health-checker:1.0.0 watch
```

Смотрите отчёты через `docker logs -f lhc`. Нажмите Ctrl+C, чтобы выйти из просмотра. Для остановки используйте `docker stop lhc`, для повторного запуска — `docker start lhc`.

По умолчанию диск проверяется внутри контейнера, а CPU и память могут отражать весь хост. Проверки systemd отключены. [Метрики хоста, сохранение истории и свой конфиг](docs/docker.md).

## Быстрый старт на Ubuntu

Нужна Ubuntu с работающим systemd, системным Python 3.11 или новее, `curl` и доступом к `sudo`. Выполните одну команду на машине, которую хотите проверять.

```bash
curl -fsSLo install-lhc.sh https://raw.githubusercontent.com/PREEMRU/linux-health-checker/main/install.sh && bash install-lhc.sh
```

Установщик запускает первую проверку и показывает отчёт и расписание таймера. Если настроенный сервис недоступен или метрика превысила порог, соответствующий статус будет в отчёте. Настройки хранятся в `/opt/linux-health-checker/config.toml`.

Чтобы позже посмотреть последние отчёты, откройте журнал.

```bash
sudo journalctl -u linux-health-checker.service -b -n 30 --no-pager -o cat
```

## Обновление на Ubuntu

Показать установленную версию можно командой `lhc --version`.

Таймер проверяет ветку `main` на GitHub раз в час. При появлении нового коммита он один раз пишет в журнал предложение обновиться.

```bash
sudo journalctl -u linux-health-checker-updates.service -n 20 --no-pager -o cat
lhc update
```

`lhc update` запрашивает `sudo`, сохраняет `config.toml` и проверяет новый релиз через systemd. Обновлятор переключает активную версию после успешной smoke-проверки. Если проверка падает или обновление прерывается до её завершения, активной остаётся предыдущая версия. Для установки этой команды на ВМ со старой версией один раз повторите быстрый старт.

## Локальная разработка

Для разработки нужны Linux, `make`, `uv` и Python 3.11 или новее по [pyproject.toml](pyproject.toml). CI проверяет Python 3.11 и 3.14. Выполняйте команды из корня репозитория.

```bash
uv sync --locked
uv run linux-health-checker --format pretty
make test
make coverage
make lint
```

Код приложения находится в `src/linux_health_checker/`, тесты — в `tests/`. `make coverage` проверяет порог покрытия 90%, `make lint` запускает Ruff. Модуль можно запустить через `uv run python -m linux_health_checker`.

```bash
uv build
uv tool install ./dist/linux_health_checker-1.0.0-py3-none-any.whl
linux-health-checker --help
```

`uv build` создаёт wheel и архив исходников в `dist/`. Для запуска по таймеру используется отдельный архив деплоя с исходным кодом пакета и скриптами установки.

## Диагностика

После установки на ВМ команду `lhc` можно запустить из любого каталога под своим пользователем.

```bash
lhc --diagnose-disk --format pretty
lhc --diagnose-cpu --format pretty
lhc --diagnose-ram --format pretty
lhc --diagnose "Google" --format pretty
```

## Документация

- [Настройки и диагностика](docs/usage.md) — TOML, форматы отчёта и отслеживание статусов.
- [Установка и деплой](docs/deployment.md) — systemd, права пользователя `deploy`, GitHub Actions, smoke-проверка и откат.
