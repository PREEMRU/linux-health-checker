# Linux Health Checker

[![CI](https://github.com/PREEMRU/linux-health-checker/actions/workflows/ci.yaml/badge.svg?branch=main)](https://github.com/PREEMRU/linux-health-checker/actions/workflows/ci.yaml?query=branch%3Amain)

Linux Health Checker показывает время работы сервера, среднюю нагрузку, загрузку CPU, использование RAM, диска, swap и inode. Он проверяет выбранные юниты systemd и доступность HTTP-сервисов. Утилита выводит отчёт в терминал или journal и поддерживает диагностику CPU, RAM, диска и HTTP.

## Быстрый старт на Ubuntu

Нужна Ubuntu с работающим systemd, системным Python 3.11 или новее, `curl` и доступом к `sudo`. Выполните две команды на машине, которую хотите проверять, из пустого рабочего каталога.

```bash
curl -fL -o linux-health-checker.tar.gz https://github.com/PREEMRU/linux-health-checker/archive/refs/heads/main.tar.gz
tar -xzf linux-health-checker.tar.gz && sudo bash linux-health-checker-main/deploy/install.sh
```

Установщик запускает первую проверку и показывает отчёт и расписание таймера. Если настроенный сервис недоступен или метрика превысила порог, соответствующий статус будет в отчёте. Настройки хранятся в `/opt/linux-health-checker/config.toml`.

Чтобы позже посмотреть последние отчёты, откройте журнал.

```bash
sudo journalctl -u linux-health-checker.service -b -n 30 --no-pager -o cat
```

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
uv tool install ./dist/linux_health_checker-0.1.0-py3-none-any.whl
linux-health-checker --help
```

`uv build` создаёт wheel и архив исходников в `dist/`. Для запуска по таймеру используется отдельный архив деплоя с исходным кодом пакета и скриптами установки.

## Диагностика

```bash
uv run linux-health-checker --diagnose-disk --format pretty
uv run linux-health-checker --diagnose-cpu --format pretty
uv run linux-health-checker --diagnose-ram --format pretty
uv run linux-health-checker --diagnose "Google"
```

## Документация

- [Настройки и диагностика](docs/usage.md) — TOML, форматы отчёта и отслеживание статусов.
- [Установка и деплой](docs/deployment.md) — systemd, права пользователя `deploy`, GitHub Actions, smoke-проверка и откат.
