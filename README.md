# Trenfopeus (ENG)
**English** | [Русский](#trenfopeus-ru)

## About the Project
I got tired of online services that either lack the tracks I want or remove my favorites. The solution is to use a local player where no one can take away your favorite music

<br>

## Features of the Trenfopeus Local Player

1. **Portability**: No installation required; it runs even at work without administrator rights. You can carry the player with its library on a USB flash drive without copying it to every computer, as it runs directly from the drive. Each copy of the program folder acts as a separate library, if you need it
2. **Strict Sorting and Track Safety**: Thanks to a three-layer architecture, the manual order of tracks is preserved even when shuffling a playlist. Furthermore, the player will never delete, move, or modify your tracks-any such interaction happens exclusively inside the player itself
3. **Tags**: A solid list of tracks can be visually diversified and split into separate playlists using tags. Tags are displayed on the tracks in the list, and you can assign color styles to the tags themselves. Each tag is its own mini-section with its own sorting that filters the general track list without breaking it. There is also a dedicated section for untagged tracks

<br>

## Screenshots (Will be available after Stage 4)
<details>
<summary>More Screenshots</summary>
Nothing there yet :)
</details>

<br>

## How to Use

### Getting Started
1. Open the latest version in the Releases section
2. Download the `Trenfopeus_update.zip` archive in the Assets section
3. Extract the files to a folder convenient for you
4. Run `Trenfopeus.exe` - done

### Overview
* **Adding media:** You can load tracks and videos from anywhere on your computer by simply dragging and dropping them into the track list window
* `Tracks/` - if you store files in this folder, the player can be carried on a USB flash drive along with the entire library without losing file paths
* `Themes/` - custom color palettes for the player are exported to and loaded from here
* `Orders/` - saved sorting orders are exported here
* `Icons/` - icons for all interface buttons are automatically loaded from here
* `Covers/` - thumbnails of media files that do not have embedded covers are automatically saved here

### Tip on How to Update Your Music and Video Library and Synchronize it
The most complex scenario is when you have identical libraries on your computer and on the USB drive:
* **Loading:**
1. Drag the tracks into the list in the player on the computer and close it. Now the new tracks won’t get lost among the old ones
2. Drag the tracks into the `Tracks/` folder on the computer. After launching the program, the paths will be updated to the new ones
* **Synchronization:**
3. After manual sorting, export the sorting file
4. Copy the `Tracks/` and `Orders/` folders to the player’s folder on the USB flash drive, merging them and skipping duplicate files, and then import the sorting file. Both the tracks and your sorting will be synchronized

<br>

## Development Stage

### Current
* **Stage 3: Improving the player**. Practical daily use, identifying issues and new ideas, and making changes that were not previously planned
### Past
* **Stage 1: Skeleton**. The most essential features without which the core of the player cannot function
* **Stage 2: Meat**. Additional features that were originally planned
### Future
* **Stage 4: Design**. Replacing square buttons with icons, creating a player logo, improving the shape and styles of UI objects, interaction responsiveness, and sound effects
* **Stage 5: Support**. Very rare changes to the player, as even with a seemingly completed project, new ideas may still occasionally emerge or bugs may be found

---

# Trenfopeus (RU) <a name="trenfopeus-ru"></a>
## О Проекте
Я устал от онлайн-сервисов, где либо нет нужных треков, либо удаляются твои любимые. Решение - использовать локальный плеер, где никто не заберёт твою любимую музыку

<br>

## Особенности Локального Плеера Trenfopeus

1. **Портативность**: Его не нужно устанавливать, запустится даже на работе без прав администратора. Плеер со своей библиотекой можно брать с собой на флешке, при этом не перетаскивая на каждый компьютер, ведь работает прямо через неё. Каждая копия папки программы - отдельная библиотека, если вам это нужно
2. **Жёсткая сортировка и сохранность треков**: Благодаря трёхслойной архитектуре, обеспечивается сохранность ручного порядка треков, даже при перемешивании плейлиста, а также плеер никогда не удалит, не переместит, не изменит треки - любое такое взаимодействие исключительно внутри самого плеера
3. **Теги**: Сплошной список треков можно разнообразить визуально и разбить на отдельные плейлисты с помощью тегов. Теги отображаются на треках в списке, а самим тегам можно задать цветовые стили. Каждый тег - свой минираздел со своей сортировкой, который фильтрует общий список треков, не ломая его. Для треков без тега также есть свой раздел

<br>

## Скриншоты (Будут После 4ой Стадии)
<details>
<summary>Больше Скриншотов</summary>
Пока ничего нет)
</details>

<br>

## Как Пользоваться

### Начало
1. В разделе Releases открыть самую последнюю версию
2. В разделе Assets скачать архив `Trenfopeus_update.zip`
3. Разархивировать файлы в удобную для вас папку
4. Запустить `Trenfopeus.exe` - готово

### Обзор
* **Добавление медиа:** Загрузить треки и клипы можно из любого места на компьютере, просто перетащив их мышкой в окно списка
* `Tracks/` — если хранить файлы в этой папке, плеер можно переносить на флешке вместе со всей библиотекой без потери путей
* `Themes/` — сюда экспортируются и загружаются кастомные цветовые палитры плеера
* `Orders/` — сюда экспортируются сохранённые варианты сортировки
* `Icons/` — отсюда автоматически подгружаются иконки для всех кнопок интерфейса
* `Covers/` — сюда автоматически сохраняются превью медиафайлов, у которых нет встроенных обложек

### Совет Как Обновлять Библиотеку Музыки и Видеоклипов и Синхронизировать Её
Самый сложный сценарий - у вас идентичные библиотеки на компьютере и флешке:
* **Загрузка:**
1. Перетащить треки в список в плеере на компьютере и закрыть его. Теперь новые треки не потеряются среди старых
2. Перетащить треки в папку `Tracks/` на компьютере. После запуска программы пути обновятся на новые
* **Синхронизация:**
3. После ручной сортировки, экспортируйте файл сортировки
4. Копировать в папку плеера на флешке папки `Tracks/` и `Orders/` с их слиянием и пропуском повторяющихся файлов, а затем импортируйте файл сортировки. И треки, и ваша сортировка синхронизируются 

<br>

## Стадия Разработки

### Сейчас
* **3 стадия: Улучшение плеера**. Практическое его использование, выявление проблем, новых идей и внесение изменений, которые ранее не были запланированы
### Было
* **1 стадия: Скелет**. Самые важные функции без которых не работает основа плеера
* **2 стадия: Мясо**. Дополнительные функции, которые были изначально запланированы
### Будет
* **4 стадия: Дизайн**. Замена квадратных кнопок на иконки, логотип плеера, улучшение формы и стилей объектов, отзывчивость от взаимодействия, звуковые эффекты
* **5 стадия: Поддержка**. Очень редкие изменения в плеере, ведь даже при, казалось бы, завершённом проекте, всё ещё могут редко появляться новые идеи или находиться баги
