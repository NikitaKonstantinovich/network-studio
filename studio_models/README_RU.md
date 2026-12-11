# Network Studio на NVIDIA GPU

Для создания трёх собственных моделей и запуска полного MNIST на RTX 3070 нажмите **«Свои уравнения MNIST…»**. Кнопка **«Библиотека моделей…»** открывает базовые модели программы, примеры и личные редакции. Выбор, просмотр уравнений, копирование и ручной ввод описаны в [инструкции к редактору уравнений](digits/EQUATION_MODELS_RU.md).

## Запуск готового релиза

Распакуйте ZIP и откройте **launch.cmd**. В поставке есть Python с Tk и NumPy для редактора и CPU MNIST. Для RTX 3070 установите Git, CUDA Toolkit 12.6 и Visual Studio 2022 Build Tools с C++ x64. В папке выпуска запустите **setup-gpu.cmd**, дождитесь установки GeNN 5.5.0 и заново откройте редактор. Для полного MNIST выберите папку с четырьмя архивами IDX или включите загрузку в GUI. [Инструкция для Windows](https://github.com/NikitaKonstantinovich/network-studio/blob/v2026.12.11/docs/INSTALL_RU.md)

## Сборка для Windows

Из корня рабочей копии выполните команды в PowerShell. Нужны Python x64 с Tk, CMake, Visual Studio с компонентом C++ x64 и Windows SDK. Для GeNN установите совместимые драйвер NVIDIA и CUDA Toolkit. Проверенная комбинация для RTX 3070 — Python 3.13, GeNN 5.5.0, CUDA Toolkit 12.6, драйвер 576.80. Установщик использует Git и создаёт локальную среду в `build/genn-env`.

```powershell
.\studio_models\install-genn.ps1
.\build.ps1 -Test -Smoke
$cli = '.\build\Release\network_studio_cli.exe'
$gui = '.\build\Release\network_studio.exe'
& $cli --devices
& $gui
```

Рабочая копия позволяет строить параллельные варианты, например `.\build.ps1 -BuildRoot build/author -Test -Smoke`. У такого варианта EXE находятся в `build/author/Release`. При переносе сборки скопируйте оба EXE и каталог `studio_models` рядом с ними. На целевой машине установите соответствующее Python-окружение. Переменная `NETWORK_STUDIO_PYTHON` выбирает интерпретатор запуска и Tk, а `NETWORK_STUDIO_ENGINE_PYTHON` — интерпретатор с PyGeNN и NumPy. Без CUDA штатный C++-решатель работает автономно. CPU-эталону уравнений достаточно Python; протоколам опытов на CPU нужен также NumPy.

## Изменение уравнения и повтор

1. Нажмите **«Авторские модели и GPU…»**, откройте пример **«Замкнутая сеть»** и выберите популяцию `glia`. Окно показывает тип, поля ОДУ, параметры экземпляра и единицы времени. Вкладка **«Контакты популяции»** показывает входящие и исходящие связи выбранного элемента.
2. В поле `d(ca)/dt` замените `(trace - ca) / tauCa` на `(2 * trace - ca) / tauCa`. Нажмите **«Проверить»**, сохраните JSON под новым именем, откройте его снова. Кнопка **«JSON…»** позволяет менять определения типов, их версии, условия событий, назначения и соединения. Кнопка **«Наблюдения…»** добавляет в историю выбранные индексы и координаты.
3. Выберите `genn`, карту и пустой каталог результата. **«Шаг»** выполняет один такт. **«Пауза»** останавливает расчёт на границе завершённого шага; **«Запуск / продолжить»** продолжает тот же процесс. Во время компиляции работает **«Остановить»**. Ошибки валидатора и компилятора появляются в редакторе. Закрытие приложения завершает подчинённые процессы.
4. Во вкладке **«Результаты»** выберите записанный канал и посмотрите траекторию. В каталоге опыта находятся `config.json`, `trace.csv`, `summary.json`. Для CLI задайте тот же сохранённый файл.

```powershell
& $cli --config studio_models/examples/closed_loop.json --validate
& $cli --config studio_models/examples/closed_loop.json --backend genn --device 0 --output build/closed-gpu
& $cli --config studio_models/examples/closed_loop.json --backend reference --output build/closed-cpu
& $cli --config studio_models/examples/closed_loop.json --backend reference --stop-step 185 --checkpoint build/reference-checkpoint.json --output build/early
& $cli --resume build/reference-checkpoint.json --output build/late
& $cli --preset 0 --backend native --duration .02 --output build/native-example
```

Авторские уравнения используют явный Эйлер на фиксированной сетке. `--sample-steps N` задаёт число шагов между снимками. Значения в файле истории следуют за скачками на границе шага. Доступные типы, округление задержек, порядок обновления STDP, параметры кеша и правила этапов описаны в [формате моделей](MODELS_RU.md). Для классических конфигураций сохранены адаптивный RK4, локализация событий и строгая проверка NSCP. В инспекторе штатного астроцита раскройте **«Записываемые координаты»** и выберите нужные поля. Старые конфигурации сохраняют все семь координат. Выборочная запись астроцитов использует Config JSON 11.

В CPU-эталоне уравнений контрольная точка сохраняет состояние всех популяций, счётчики событий, следы STDP, отложенные сигналы и состояние этапа. Для её открытия из GUI используйте **«Открыть…»**. Кнопка **«Контрольная точка…»** ставит опыт на паузу и сохраняет состояние. Для GeNN-моделей уравнений и лабиринта доступен повтор от сохранённых входов и исходных условий. MNIST сохраняет контрольные точки на границах изображений и поддерживает продолжение на том же вычислительном ядре и устройстве. Настройки, ход расчёта, топология, графики и сравнение двух размеров доступны в редакторе. [Руководство по MNIST](digits/MANUAL_RU.md)

## Парные опыты

Каждый запуск записывает файлы в отдельный пустой каталог. В редакторе для лабиринта выберите `cuda` или `cpu`, для MNIST — `genn` или `cpu`. В поле **«Входы опыта»** можно выбрать манифест лабиринта или каталог завершённого опыта MNIST. Сохранённые входы используются в обеих ветвях.

```powershell
& $cli --config studio_models/navigation/maze.json --backend cuda --output build/maze-short
& $cli --config studio_models/navigation/maze.json --backend cpu --inputs build/maze-short/inputs.json --output build/maze-replay
& $cli --experiment maze --mode code-timer --protocol single --full --backend cuda --output build/maze-single-full
& $cli --experiment maze --mode paper-ode --protocol return --full --backend cuda --output build/maze-return-full
& $cli --config studio_models/digits/smoke.json --backend genn --output build/digits-short
& $cli --config studio_models/digits/smoke.json --backend cpu --inputs build/digits-short --output build/digits-replay
& $cli --config studio_models/digits/full.json --outputs 225 --backend genn --data build/mnist-data --download --output build/digits-225-full
& $cli --config studio_models/digits/full.json --outputs 400 --backend genn --data build/mnist-data --output build/digits-400-full
& $cli --experiment scale --device 0 --config studio_models/scale.json --output build/scale-local
```

Для лабиринта специализированный C++/CUDA-модуль выполняет окна решений для пакета независимых агентов. Варианты `code-timer`, `code-ode` и `paper-ode` раздельно определяют сенсор и астроцит. Для MNIST сеть использует PyGeNN или CPU-эталон, сохраняя начальные веса, метки, маски, последовательности изображений и измерения по каждому повтору. [Методика навигации](navigation/README.md) · [Протокол MNIST и кривые восстановления](digits/README.md) · [Сценарий для RTX 4090 и RTX 5090](SCALE_RU.md).

## Сквозная проверка интерфейса

Следующая команда открывает штатный GUI, приводит в действие элементы редактора через Tk и возвращает код завершения. Автоматизированы выбор астроцита, изменение уравнения, проверка, сохранение, повторное открытие, выбор GPU, шаг, пауза, продолжение, экспорт и побайтовое сравнение с CLI. Для парного лабиринта сравниваются также входы, маршруты и метрики. Входной каталог проверки должен быть новым.

```powershell
$p = Start-Process $gui -ArgumentList '--author-smoke build/gui-author-check' -PassThru -Wait
if ($p.ExitCode) { throw "GUI verification failed" }
Get-Content build/gui-author-check/acceptance.json
```
