# <img src="assets/qtranslate-banner.svg" width="880" alt="QTranslate — экранный переводчик для Windows">

Переводите выделенный текст и надписи на экране, не переключаясь между окнами. QTranslate работает в системном трее Windows x64. Интерфейс на русском языке.

**[Скачать QTranslate.exe](https://github.com/OsanRey/QTranslate/releases/latest/download/QTranslate.exe)** · [Все выпуски](https://github.com/OsanRey/QTranslate/releases) · [История изменений](source/VERSION_HISTORY.md)

## Быстрый запуск

1. Сохраните **QTranslate.exe** в отдельную папку и запустите. Python и установка не требуются.
2. Выделите текст и нажмите **Ctrl + Ё**. Перевод появится рядом с выделением.
3. Если текст на картинке или его нельзя выделить, нажмите **Ctrl + Shift + Ё** и обведите нужную область.

На английской раскладке используйте клавишу с обратной кавычкой под Esc. В меню значка в трее можно изменить сочетания клавиш, выбрать переводчик, настроить автозапуск или поставить перехват на паузу.

## Перевод и распознавание

| Режим | Как работает |
| --- | --- |
| Google и Яндекс | Текст отправляется в онлайн-сервис. Для определения языка используется Яндекс. |
| Встроенный офлайн | При первом выборе скачайте NLLB-200 600M или M2M100 418M. После загрузки интернет для перевода не нужен. |
| LM Studio и Ollama | Запустите сервер отдельно, затем выберите адрес и модель в настройках QTranslate. |
| Распознавание экрана | Базовые модели PP-OCR входят в EXE и работают локально. Дополнительный PaddleOCR-VL загружается отдельно. |

В окне результата можно скопировать перевод или заменить выделение. Кнопка **Яндекс ↗** открывает исходный текст на сайте Яндекса с той же языковой парой. Она доступна для ссылок до 2000 символов. Текст входит в адрес страницы и может сохраниться в истории браузера.

## Обновление

Завершите работу через меню в трее и замените EXE. Сохраните папку `models` или выбранный каталог моделей. Папка `_internal` нужна только старой папочной сборке. Настройки хранятся в `%LOCALAPPDATA%\SimpleQTranslate\config.json`.

## Сборка из исходников

Понадобится Python 3.13 x64 с Tcl/Tk. Откройте PowerShell в корне репозитория.

```powershell
py -3.13 -m venv build_env
.\build_env\Scripts\python.exe -m pip install -r source\requirements.txt
$tcl = .\build_env\Scripts\python.exe -c "import sys; print(sys.base_prefix + '/tcl')"
New-Item -ItemType Directory -Force build_support | Out-Null
Copy-Item "$tcl\tcl8.6", "$tcl\tk8.6" -Destination build_support -Recurse -Force
& '.\компилятор onefile.bat' --no-ui
```

Результат сборки — `release\OneFile\QTranslate.exe`. Для папочной версии используйте `компилятор.bat`.

### Проверка

```powershell
Set-Location source
..\build_env\Scripts\python.exe -B -m unittest discover -s tests
```
