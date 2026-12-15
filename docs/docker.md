# Запуск в Docker

Из корня репозитория на Linux соберите образ и запустите проверку.

```bash
docker build -t lhc:local .
docker run --rm --read-only --cap-drop ALL lhc:local --format pretty
```

Контейнер печатает один отчёт и завершается с обычным кодом проверки (0–3).
Внутри работает Python от UID 65532. Установщик Ubuntu, таймер systemd
и команда обновления здесь не используются. После изменения исходников соберите образ заново.

По умолчанию [профиль контейнера](../deploy/container.toml) отключает проверки
сервисов и не задаёт HTTP-адресов. Имя машины берётся из контейнера.
CPU, RAM, swap, uptime и load average читаются из доступного Linux-окружения
и могут отражать весь хост. Лимиты cgroups пока не учитываются.
Диск и inode относятся к файловой системе по пути `disk.path` внутри контейнера.

## Метрики хоста

Для разового отчёта достаточно передать четыре файла из procfs.
В примере каталог состояния также сохраняется в именованном томе.

```bash
docker run --rm --read-only --network none --cap-drop ALL \
  --hostname "$(hostname)" \
  -e LINUX_HEALTH_CHECKER_PROC_ROOT=/host/proc \
  -v /proc/stat:/host/proc/stat:ro \
  -v /proc/meminfo:/host/proc/meminfo:ro \
  -v /proc/loadavg:/host/proc/loadavg:ro \
  -v /proc/uptime:/host/proc/uptime:ro \
  -v lhc-data:/var/lib/linux-health-checker \
  lhc:local --track-status --format json
```

Эта команда рассчитана на локальный Docker Engine под Linux. Она не открывает
список процессов хоста. Для диагностики процессов CPU и RAM на хосте используйте
нативную установку. Диск в этом примере по-прежнему проверяется внутри контейнера.
Чтобы проверить заполнение другого раздела, подключите пустой каталог с этого раздела
в режиме `:ro` и укажите точку монтирования в `disk.path`. Диагностика файлов
увидит только содержимое подключённого каталога.

`LINUX_HEALTH_CHECKER_PROC_ROOT` и `LINUX_HEALTH_CHECKER_STATE_DIR` принимают
абсолютные пути. При отсутствии файла метрики в выбранном каталоге проверка
не переключается на локальный `/proc`. Образ задаёт каталог состояния
`/var/lib/linux-health-checker`. Флаг `--track-status` сохраняет последние статусы
в `status.json`. Явный `--state-file` или `LINUX_HEALTH_CHECKER_STATE_FILE`
имеет приоритет над каталогом. При запуске без отслеживания и истории запись не нужна.

## Постоянный мониторинг

```bash
docker run --rm --name lhc-watch --read-only --cap-drop ALL \
  -v lhc-data:/var/lib/linux-health-checker \
  lhc:local watch --interval 60 --format json --track-status
```

Отчёты поступают в stdout отдельными строками без TTY. Для штатной остановки
выполните `docker stop lhc-watch`. Если проверки могут занимать больше времени,
задайте таймаут остановки, достаточный для завершения текущего прогона.

Чтобы хранить также `history.db`, включите [историю](usage.md#история-отчётов)
в своём TOML и подключайте тот же том при повторных запусках.

## Свой конфиг

```bash
cp deploy/container.toml ./lhc-docker.toml
docker run --rm --read-only --cap-drop ALL \
  -v "$PWD/lhc-docker.toml:/etc/lhc.toml:ro" \
  lhc:local --config /etc/lhc.toml --format pretty
```

Сохраните пустую таблицу `[services]`, иначе по умолчанию включится проверка
SSH через systemctl. Для HTTP добавьте [адреса в TOML](usage.md).
Запросы выполняются из сети контейнера, поэтому localhost указывает на сам контейнер.
