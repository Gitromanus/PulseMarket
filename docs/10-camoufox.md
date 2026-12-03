# Camoufox как движок отпечатков (`provider = camoufox`)

Бесплатный патченный Firefox: подмена navigator/экрана/WebGL/шрифтов/аудио/
WebRTC/timezone в C++, GeoIP под прокси, humanize ввода. Подходит для Ozon
там, где патченный Chromium ShardBrowser получает пустую капчу: на одном и
том же LTE-IP Camoufox открыл главную Ozon, а ShardBrowser — нет.

## Установка

```powershell
cd backend
.\.venv\Scripts\pip.exe install -U "camoufox[geoip]"
.\.venv\Scripts\python.exe -m camoufox fetch
```

`fetch` скачивает движок (~1.3 ГБ) и GeoIP-базу. Если на `C:` мало места,
кэш можно увести на другой диск junction'ом:

```powershell
mkdir D:\pf-camoufox
cmd /c mklink /J "%LOCALAPPDATA%\camoufox" "D:\pf-camoufox"
```

## Почему Camoufox, а не ShardBrowser

Проверка на одном IP `178.176.81.33` через один LTE-прокси:

| Движок | Результат |
|---|---|
| ShardBrowser | `Antibot Captcha`, пустая страница (403) |
| Vanilla Chrome | главная Ozon |
| Camoufox | главная Ozon, `captchaDone=true` |

То есть дело не в IP и не в прокси, а в движке. ShardBrowser для Ozon сейчас
не используем.

## Как работает провайдер

`backend/app/browser/providers.py` → `CamoufoxProvider`:

- профиль приложения = `user_data_dir` `<папка профиля>/camoufox`;
  путь можно изменить настройкой `browser.camoufox_dir` (см. ниже);
- отпечаток генерируется один раз (`generate_fingerprint(os="windows")`) и
  лежит в `<папка профиля>/camoufox/fingerprint.json`; повторные запуски
  берут его же, поэтому visitorId не дрейфует;
- `persistent_context=True`: куки, localStorage и IndexedDB живут в папке
  профиля;
- прокси передаётся как `{"server": "...", "username": "...", "password": "..."}`;
- `geoip=True` при наличии прокси: timezone/locale/WebRTC IP под выходной IP;
- `locale` берётся из `browser.locale` (по умолчанию `ru-RU`);
- `humanize=True`: клики/ввод идут через humanize-движок Camoufox, наши
  `human.*` при этом продолжают работать;
- `headless` — из настроек; для ручного решения капчи ставьте `false`.

Окно Camoufox — Firefox, поэтому кнопка «Показать/Спрятать» по HWND для него
не работает (как и у внешних CDP-провайдеров).

## Настройки

| поле | смысл |
|---|---|
| `browser.provider` | `camoufox` |
| `browser.locale` | `ru-RU` |
| `browser.headless` | `false` для капчи |
| `general.proxies_file` | пул прокси (LTESpace и т. п.) |

### Куда писать профили (другой диск)

Профили Camoufox — это Firefox `user-data-dir` вместе с `fingerprint.json`,
и они быстро занимают место. Поле `browser.camoufox_dir` («Папка профилей
Camoufox» в настройках) задаёт базовый каталог:

- пусто (по умолчанию) — `<папка профиля>/camoufox`, рядом с профилем приложения;
- задано (`D:\camoufox-profiles`) — каждый профиль получает подпапку со своим
  именем: `D:\camoufox-profiles\profile-01`;
- поддерживаются `%LOCALAPPDATA%`, `$HOME` и `~` в пути.

Путь применяется при следующем открытии профиля. Уже созданные профили
останутся в старом месте — перенесите их папки вручную, чтобы не потерять
куки. Старый и новый путь можно связать junction'ом:

```powershell
cmd /c mklink /J "%APPDATA%\pf-automation\profiles\noauth\auto-0001\camoufox" "D:\camoufox-profiles\auto-0001"
```

Не путайте это с кэшем движка `%LOCALAPPDATA%\camoufox` (~1.3 ГБ, см.
раздел «Установка»): `camoufox_dir` отвечает только за данные профилей.

Прокси берутся из пула по кругу, без закрепления за профилем; при блокировке
прогрев сам берёт следующий адрес из пула (см. `docs/09-shardbrowser.md`,
раздел про fallback).

## Ограничения

- Camoufox представляется Firefox. Часть сайтов проверяет SpiderMonkey/
  Firefox-специфику; Ozon на тесте это пропустил.
- Один процесс Firefox на профиль. 100 одновременных окон — это много RAM;
  на практике 5–15 параллельно.
- Первый запуск качает движок; без интернета/кэша профиль не стартует.
- GeoIP делает запрос через прокси; если прокси блокирует geo-API,
  используйте `geoip=False` и задайте `locale`/таймзону вручную (пока
  провайдер включает geoip только при наличии прокси).
- Отпечаток стабилен, но при смене `os`/шаблона или удалении
  `fingerprint.json` он изменится — это новый профиль для сайта.
- Это не гарантия обхода любого антибота: IP, поведение и возраст профиля
  остаются важнее.

## Диагностика

- `Camoufox не установлен` → установите пакет и выполните `camoufox fetch`.
- `Unable to create a ZSTDSeekContext` → повреждён `fpgen/data/values.dat.zst`.
  Лечится распаковкой в `values.dat` рядом (или переустановкой `fpgen`).
- `Camoufox не запустился` → проверьте свободное место и вывод
  `python -m camoufox fetch`.
- Пустая капча Ozon → сначала очистка куков и reload (общий код), затем
  смена прокси; если не помогает — IP/диапазон заблокирован.
