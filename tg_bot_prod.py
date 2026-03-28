import asyncio
import logging
import json
import os
import traceback
import ssl
import aiohttp
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import Message, KeyboardButton, ReplyKeyboardMarkup, InlineKeyboardMarkup, InlineKeyboardButton, \
    CallbackQuery
from aiogram.filters import Command
from aiogram.client.bot import DefaultBotProperties

# Импорты для календаря
from aiogram_calendar import SimpleCalendar, SimpleCalendarCallback
from blocked_dates import (
    add_blocked_date, remove_blocked_date, get_all_blocked_dates,
    format_date_for_display, is_date_blocked
)

# Загружаем переменные окружения
load_dotenv()

# Конфигурация из .env
BOT_TOKEN = os.getenv('BOT_TOKEN')
MAX_RESTARTS = int(os.getenv('MAX_RESTARTS', '10'))

# Файл для хранения пользователей
USERS_FILE = 'users.json'

# Настраиваем логирование
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Глобальные переменные для управления
bot_running = False
bot_task = None
restart_count = 0
main_bot_instance = None
main_bot_stop_event = None


# Загрузка пользователей из файла
def load_users():
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, 'r', encoding='utf-8') as f:
                return set(json.load(f))
        except Exception as e:
            logger.error(f"Ошибка загрузки пользователей: {e}")
            return set()
    return set()


# Сохранение пользователей в файл
def save_users(users_set):
    try:
        with open(USERS_FILE, 'w', encoding='utf-8') as f:
            json.dump(list(users_set), f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Ошибка сохранения пользователей: {e}")


# Хранилище пользователей (загружаем при старте)
users = load_users()
logger.info(f"📂 Загружено {len(users)} пользователей из файла")


async def create_bot():
    """Создает и возвращает экземпляр бота (без прокси)"""
    try:
        logger.debug(f"Создаю сессию без прокси")

        # УСТАНАВЛИВАЕМ ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ ДЛЯ ОТКЛЮЧЕНИЯ SSL
        os.environ['SSL_CERT_FILE'] = ''
        os.environ['REQUESTS_CA_BUNDLE'] = ''

        # Создаем сессию без прокси
        session = AiohttpSession()

        bot = Bot(
            token=BOT_TOKEN,
            session=session,
            default=DefaultBotProperties(parse_mode='HTML')
        )
        logger.info(f"✅ Сессия без прокси создана")
        return bot, session
    except Exception as e:
        logger.error(f"❌ Ошибка создания сессии: {e}")
        logger.error(traceback.format_exc())
        return None, None


# Альтернативный вариант - если ничего не помогает, создаем кастомную сессию
async def create_bot_alternative():
    """Альтернативный способ создания бота с полным контролем SSL (без прокси)"""
    try:
        logger.debug(f"Создаю кастомную сессию без прокси")

        # СОЗДАЕМ SSL КОНТЕКСТ С ОТКЛЮЧЕННОЙ ПРОВЕРКОЙ
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE

        # СОЗДАЕМ КАСТОМНЫЙ КОННЕКТОР
        from aiohttp import ClientSession, TCPConnector

        # СОЗДАЕМ СОЕДИНЕНИЕ БЕЗ ПРОКСИ
        connector = TCPConnector(ssl=ssl_context)

        # СОЗДАЕМ КАСТОМНУЮ СЕССИЮ
        class CustomAiohttpSession(AiohttpSession):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self._connector = connector

        session = CustomAiohttpSession()

        bot = Bot(
            token=BOT_TOKEN,
            session=session,
            default=DefaultBotProperties(parse_mode='HTML')
        )
        logger.info(f"✅ Кастомная сессия без прокси создана (SSL отключен)")
        return bot, session
    except Exception as e:
        logger.error(f"❌ Ошибка создания кастомной сессии: {e}")
        logger.error(traceback.format_exc())
        return None, None


dp = Dispatcher()


def get_main_keyboard():
    """Создает reply клавиатуру с кнопками управления"""
    keyboard = [
        [KeyboardButton(text="🚀 Запустить скрипт"), KeyboardButton(text="⏹️ Остановить скрипт")],
        [KeyboardButton(text="📊 Статус скрипта"), KeyboardButton(text="🔄 Перезапустить скрипт")],
        [KeyboardButton(text="📅 Управление датами"), KeyboardButton(text="❓ Помощь")]
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        input_field_placeholder="Выберите действие..."
    )


@dp.message(Command('start'))
async def start_command(message: Message):
    """Показывает меню с кнопками и добавляет пользователя в список рассылки"""
    user_id = message.from_user.id
    users.add(user_id)
    save_users(users)
    logger.info(f"➕ Пользователь {user_id} добавлен в список рассылки. Всего пользователей: {len(users)}")

    await message.answer(
        "🤖 **Управление скриптом CleanWhale**\n\n"
        "Вы подписались на уведомления о заказах!\n"
        "Используйте кнопки ниже для управления:",
        reply_markup=get_main_keyboard(),
        parse_mode='Markdown'
    )


@dp.message(Command('blocked'))
async def cmd_blocked_dates(message: Message):
    """Команда /blocked - показывает заблокированные даты"""
    dates = get_all_blocked_dates()

    if not dates:
        text = "📋 Нет заблокированных дат"
    else:
        text = "📋 **Заблокированные даты:**\n\n"
        for date in dates:
            text += f"• {format_date_for_display(date)}\n"
        text += f"\nВсего: {len(dates)} дат"

    await message.answer(text, parse_mode='Markdown', reply_markup=get_main_keyboard())


@dp.message(F.text == "🚀 Запустить скрипт")
async def start_script(message: Message):
    """Запуск скрипта"""
    global bot_running, bot_task, restart_count, main_bot_stop_event

    logger.info(f"Нажата кнопка 'Запустить скрипт' пользователем {message.from_user.id}")

    if bot_running:
        logger.warning("Попытка запустить уже запущенный скрипт")
        await message.answer("⚠️ скрипт уже запущен!", reply_markup=get_main_keyboard())
        return

    await message.answer("▶️ Запускаю скрипт...", reply_markup=get_main_keyboard())

    restart_count = 0

    # Создаем событие для остановки
    main_bot_stop_event = asyncio.Event()

    try:
        # Импортируем main функцию из script_prod.py
        logger.debug("Импортирую script_prod модуль")
        import script_prod as main_module
        logger.debug("Модуль успешно импортирован")

        # Запускаем скрипт в отдельной задаче
        bot_running = True
        bot_task = asyncio.create_task(run_main_script(main_module.main), name="CleanWhaleScript")
        logger.info(f"Создана задача для скрипта: {bot_task.get_name()}")

        await message.answer("✅ Скрипт успешно запущен!", reply_markup=get_main_keyboard())
    except Exception as e:
        logger.error(f"Ошибка при запуске скрипта: {e}")
        logger.error(traceback.format_exc())
        bot_running = False
        await message.answer(f"❌ Ошибка запуска: {str(e)[:100]}", reply_markup=get_main_keyboard())


@dp.message(F.text == "⏹️ Остановить скрипт")
async def stop_script(message: Message):
    """Остановка скрипта"""
    global bot_running, bot_task, main_bot_stop_event

    logger.info(f"Нажата кнопка 'Остановить скрипт' пользователем {message.from_user.id}")

    if not bot_running or not bot_task:
        logger.warning("Попытка остановить не запущенный скрипт")
        await message.answer("⚠️ скрипт не запущен!", reply_markup=get_main_keyboard())
        return

    await message.answer("⏹️ Останавливаю скрипт...", reply_markup=get_main_keyboard())

    try:
        # Устанавливаем событие остановки
        if main_bot_stop_event:
            logger.debug("Устанавливаю событие остановки")
            main_bot_stop_event.set()

        # Отменяем задачу
        logger.debug("Отменяю задачу скрипта")
        bot_task.cancel()

        try:
            await asyncio.wait_for(bot_task, timeout=5.0)
            logger.debug("Задача успешно завершена")
        except asyncio.TimeoutError:
            logger.warning("Таймаут при остановке скрипта")
        except asyncio.CancelledError:
            logger.debug("Задача отменена")
        except Exception as e:
            logger.error(f"Ошибка при остановке: {e}")

        bot_running = False
        bot_task = None
        main_bot_stop_event = None

        await message.answer("⏹️ скрипт остановлен", reply_markup=get_main_keyboard())
    except Exception as e:
        logger.error(f"Ошибка при остановке: {e}")
        logger.error(traceback.format_exc())
        await message.answer(f"❌ Ошибка остановки: {str(e)[:100]}", reply_markup=get_main_keyboard())


@dp.message(F.text == "🔄 Перезапустить скрипт")
async def restart_script(message: Message):
    """Перезапуск скрипта"""
    global bot_running, bot_task, restart_count, main_bot_stop_event

    logger.info(f"Нажата кнопка 'Перезапустить скрипт' пользователем {message.from_user.id}")

    await message.answer("🔄 Перезапускаю скрипт...", reply_markup=get_main_keyboard())

    try:
        # Останавливаем если запущен
        if bot_running and bot_task:
            logger.debug("Останавливаем текущий скрипт")
            if main_bot_stop_event:
                main_bot_stop_event.set()

            bot_task.cancel()
            try:
                await asyncio.wait_for(bot_task, timeout=5.0)
            except:
                pass

        # Сбрасываем счетчик перезапусков
        restart_count = 0

        # Создаем новое событие
        main_bot_stop_event = asyncio.Event()

        # Запускаем заново
        logger.debug("Импортирую script_prod модуль для перезапуска")
        import script_prod as main_module

        bot_running = True
        bot_task = asyncio.create_task(run_main_script(main_module.main), name="CleanWhaleScript")
        logger.info("скрипт перезапущен")

        await message.answer("✅ скрипт перезапущен!", reply_markup=get_main_keyboard())
    except Exception as e:
        logger.error(f"Ошибка при перезапуске: {e}")
        logger.error(traceback.format_exc())
        await message.answer(f"❌ Ошибка перезапуска: {str(e)[:100]}", reply_markup=get_main_keyboard())


@dp.message(F.text == "📊 Статус скрипта")
async def status_script(message: Message):
    """Статус скрипта"""
    logger.info(f"Нажата кнопка 'Статус скрипта' пользователем {message.from_user.id}")

    blocked_dates = get_all_blocked_dates()

    status_text = f"📊 **Статус скрипта:**\n\n"
    status_text += f"**Состояние:** {'✅ РАБОТАЕТ' if bot_running else '❌ ОСТАНОВЛЕН'}\n"
    status_text += f"**Перезапусков:** {restart_count}\n"
    status_text += f"**Пользователей в рассылке:** {len(users)}\n"
    status_text += f"**Заблокированных дат:** {len(blocked_dates)}\n"

    if bot_running and bot_task:
        status_text += f"**Задача:** {bot_task.get_name()}\n"
        status_text += f"**Выполняется:** {not bot_task.done()}\n"
        if bot_task.done():
            try:
                bot_task.result()
            except Exception as e:
                status_text += f"**Ошибка:** {str(e)[:100]}"

    await message.answer(status_text, parse_mode='Markdown', reply_markup=get_main_keyboard())


@dp.message(F.text == "📅 Управление датами")
async def manage_dates(message: Message):
    """Меню управления заблокированными датами"""
    keyboard = [
        [InlineKeyboardButton(text="➕ Заблокировать дату", callback_data="block_date")],
        [InlineKeyboardButton(text="➖ Разблокировать дату", callback_data="unblock_date")],
        [InlineKeyboardButton(text="📋 Список заблокированных дат", callback_data="list_blocked_dates")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")]
    ]
    inline_kb = InlineKeyboardMarkup(inline_keyboard=keyboard)

    await message.answer(
        "📅 **Управление заблокированными датами**\n\n"
        "Вы можете заблокировать даты, в которые бот НЕ должен брать заказы.",
        reply_markup=inline_kb,
        parse_mode='Markdown'
    )


@dp.message(F.text == "❓ Помощь")
async def help_command(message: Message):
    """Помощь по кнопкам"""
    logger.info(f"Нажата кнопка 'Помощь' пользователем {message.from_user.id}")

    help_text = """
🤖 **Управление скриптом CleanWhale**

**Кнопки управления:**
🚀 Запустить скрипт - Запуск скрипта
⏹️ Остановить скрипт - Остановка скрипта
🔄 Перезапустить скрипт - Перезапуск скрипта
📊 Статус скрипта - Статус скрипта
📅 Управление датами - Блокировка/разблокировка дат
❓ Помощь - Показать это сообщение

**Команды:**
/blocked - Показать заблокированные даты

**Информация:**
• Макс. перезапусков: {}
    """.format(MAX_RESTARTS)

    await message.answer(help_text, parse_mode='Markdown', reply_markup=get_main_keyboard())


# Обработчики callback-запросов для управления датами
@dp.callback_query(F.data == "block_date")
async def block_date_start(callback: CallbackQuery):
    """Показывает календарь для выбора даты блокировки"""
    await callback.message.edit_text(
        "📅 Выберите дату, которую хотите ЗАБЛОКИРОВАТЬ:",
        reply_markup=await SimpleCalendar().start_calendar()
    )
    await callback.answer()


@dp.callback_query(F.data == "unblock_date")
async def unblock_date_start(callback: CallbackQuery):
    """Показывает календарь для выбора даты разблокировки"""
    await callback.message.edit_text(
        "📅 Выберите дату, которую хотите РАЗБЛОКИРОВАТЬ:",
        reply_markup=await SimpleCalendar().start_calendar()
    )
    await callback.answer()


@dp.callback_query(F.data == "list_blocked_dates")
async def list_blocked_dates_handler(callback: CallbackQuery):
    """Показывает список всех заблокированных дат"""
    dates = get_all_blocked_dates()

    if not dates:
        text = "📋 Нет заблокированных дат"
    else:
        text = "📋 **Заблокированные даты:**\n\n"
        for date in dates:
            text += f"• {format_date_for_display(date)}\n"
        text += f"\nВсего: {len(dates)} дат"

    keyboard = [[InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_dates_menu")]]
    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
        parse_mode='Markdown'
    )
    await callback.answer()


@dp.callback_query(F.data == "back_to_dates_menu")
async def back_to_dates_menu(callback: CallbackQuery):
    """Возврат в меню управления датами"""
    keyboard = [
        [InlineKeyboardButton(text="➕ Заблокировать дату", callback_data="block_date")],
        [InlineKeyboardButton(text="➖ Разблокировать дату", callback_data="unblock_date")],
        [InlineKeyboardButton(text="📋 Список заблокированных дат", callback_data="list_blocked_dates")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")]
    ]
    await callback.message.edit_text(
        "📅 **Управление заблокированными датами**",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
        parse_mode='Markdown'
    )
    await callback.answer()


@dp.callback_query(F.data == "back_to_main")
async def back_to_main(callback: CallbackQuery):
    """Возврат в главное меню"""
    await callback.message.delete()
    await callback.message.answer(
        "🤖 Главное меню:",
        reply_markup=get_main_keyboard()
    )
    await callback.answer()


@dp.callback_query(SimpleCalendarCallback.filter())
async def process_calendar(callback: CallbackQuery, callback_data: SimpleCalendarCallback):
    """Обрабатывает выбор даты в календаре"""
    calendar = SimpleCalendar()
    selected, date = await calendar.process_selection(callback, callback_data)

    if selected:
        # Форматируем дату
        date_str = date.strftime("%Y-%m-%d")
        display_date = date.strftime("%d.%m.%Y")

        # Определяем, что мы делаем (блокируем или разблокируем)
        original_message = callback.message.text

        if "ЗАБЛОКИРОВАТЬ" in original_message:
            # Блокируем дату
            if is_date_blocked(date_str):
                await callback.message.edit_text(
                    f"⚠️ Дата {display_date} уже заблокирована!",
                    reply_markup=await SimpleCalendar().start_calendar()
                )
            else:
                add_blocked_date(date_str)
                await callback.message.edit_text(
                    f"✅ Дата {display_date} успешно ЗАБЛОКИРОВАНА!\n\n"
                    f"В этот день бот не будет брать заказы.",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="🔙 К управлению датами", callback_data="back_to_dates_menu")],
                        [InlineKeyboardButton(text="📅 Заблокировать ещё", callback_data="block_date")]
                    ])
                )

        elif "РАЗБЛОКИРОВАТЬ" in original_message:
            # Разблокируем дату
            if remove_blocked_date(date_str):
                await callback.message.edit_text(
                    f"✅ Дата {display_date} успешно РАЗБЛОКИРОВАНА!\n\n"
                    f"Теперь бот снова может брать заказы в этот день.",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="🔙 К управлению датами", callback_data="back_to_dates_menu")],
                        [InlineKeyboardButton(text="📅 Разблокировать ещё", callback_data="unblock_date")]
                    ])
                )
            else:
                await callback.message.edit_text(
                    f"⚠️ Дата {display_date} не найдена в списке заблокированных!",
                    reply_markup=await SimpleCalendar().start_calendar()
                )

    await callback.answer()


@dp.message()
async def handle_all_messages(message: Message):
    """Обработчик всех сообщений для отладки"""
    logger.debug(f"Получено сообщение: '{message.text}' от {message.from_user.id}")


async def run_main_script(main_func):
    """Запускает скрипт с возможностью остановки"""
    global restart_count, bot_running, main_bot_stop_event

    logger.info("Запуск скрипта в отдельной задаче")

    while bot_running and restart_count < MAX_RESTARTS:
        try:
            logger.debug("Вызываю main_func() скрипта")
            await main_func()
            logger.info("скрипт завершил работу нормально")
            break
        except asyncio.CancelledError:
            logger.info("⏹️ скрипт остановлен по команде")
            break
        except Exception as e:
            restart_count += 1
            error_msg = f"💥 Ошибка скрипта: {e}"
            logger.error(error_msg)
            logger.error(traceback.format_exc())

            # Отправляем уведомление об ошибке всем пользователям
            try:
                await send_msg(f"⚠️ скрипт упал. Перезапуск #{restart_count}")
            except Exception as send_error:
                logger.error(f"Ошибка отправки уведомления: {send_error}")

            if restart_count >= MAX_RESTARTS:
                logger.critical(f"❌ Достигнут лимит перезапусков ({MAX_RESTARTS})")
                bot_running = False
                break

            # Проверяем, не запрошена ли остановка
            if main_bot_stop_event and main_bot_stop_event.is_set():
                logger.info("⏹️ Получен сигнал остановки во время перезапуска")
                bot_running = False
                break

            # Ждем перед перезапуском
            wait_time = min(30 * restart_count, 300)
            logger.info(f"🔄 Перезапуск через {wait_time}с...")

            # Ждем с возможностью прерывания
            try:
                await asyncio.wait_for(
                    main_bot_stop_event.wait() if main_bot_stop_event else asyncio.sleep(wait_time),
                    timeout=wait_time
                )
                # Если событие установилось, выходим
                if main_bot_stop_event and main_bot_stop_event.is_set():
                    logger.info("Получен сигнал остановки, прерываю перезапуск")
                    bot_running = False
                    break
            except asyncio.TimeoutError:
                logger.debug("Время ожидания истекло, продолжаем перезапуск")
                continue


async def send_msg(value: str):
    """Отправка сообщения ВСЕМ пользователям"""
    global users

    # Перезагружаем пользователей из файла на всякий случай
    users = load_users()

    if not users:
        logger.warning(f"⚠️ Нет пользователей для рассылки: {value[:50]}...")
        return

    logger.info(f"📢 Рассылка {len(users)} пользователям: {value[:50]}...")
    logger.info(f"📢 Список пользователей: {users}")

    success = 0
    errors = 0

    for user_id in users:
        try:
            # ПРОБУЕМ ОБА СПОСОБА СОЗДАНИЯ БОТА
            bot, _ = await create_bot_alternative()
            await bot.send_message(chat_id=user_id, text=value)
            await bot.session.close()
            success += 1
        except Exception as e:
            logger.error(f"❌ Ошибка отправки пользователю {user_id}: {e}")
            errors += 1

    logger.info(f"✅ Рассылка завершена: успешно {success}, ошибок {errors}")


async def shutdown():
    """Принудительное завершение"""
    global bot_running, bot_task, main_bot_stop_event

    logger.info("🛑 Завершение работы...")

    if bot_task and not bot_task.done():
        logger.debug("Останавливаем задачу скрипта")
        if main_bot_stop_event:
            main_bot_stop_event.set()
        bot_task.cancel()
        try:
            await asyncio.wait_for(bot_task, timeout=5.0)
        except asyncio.TimeoutError:
            logger.warning("Таймаут при остановке задачи")
        except Exception as e:
            logger.error(f"Ошибка при остановке задачи: {e}")

    bot_running = False

    # Завершаем все остальные задачи
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    logger.debug(f"Отменяем {len(tasks)} задач")
    for task in tasks:
        task.cancel()

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    logger.info("✅ Завершено")


async def main():
    """Основная функция бота"""
    bot = None
    session = None

    try:
        # ПРОБУЕМ ОБА ВАРИАНТА СОЗДАНИЯ БОТА
        bot, session = await create_bot_alternative()
        if not bot:
            logger.warning("Альтернативный метод не сработал, пробую обычный...")
            bot, session = await create_bot()

        if not bot:
            logger.error("❌ Не удалось создать бота ни одним из методов")
            return

        logger.info("🔄 Подключаюсь к Telegram...")
        me = await bot.get_me()
        logger.info(f"✅ Успешно! Бот: @{me.username}")

        logger.info("Запускаю polling...")
        await dp.start_polling(bot)

    except Exception as e:
        logger.error(f"❌ Ошибка подключения: {e}")
        logger.error(traceback.format_exc())
        raise
    finally:
        if bot:
            await bot.session.close()
        await shutdown()


async def main_with_restart():
    """Запускает основную функцию с перезапуском"""
    local_restart_count = 0
    max_restarts = 5

    while local_restart_count < max_restarts:
        try:
            await main()
            break
        except KeyboardInterrupt:
            logger.info("🛑 Бот остановлен пользователем")
            break
        except Exception as e:
            local_restart_count += 1
            logger.error(f"💥 Критическая ошибка в основном цикле: {e}")
            logger.error(traceback.format_exc())
            logger.info(f"🔄 Автоматический перезапуск #{local_restart_count} через 5с...")

            try:
                await send_msg(f"🔄 Автоматический перезапуск #{local_restart_count} после ошибки: {str(e)[:100]}")
            except:
                pass

            await asyncio.sleep(5)

    if local_restart_count >= max_restarts:
        logger.critical("❌ Бот остановлен из-за множественных ошибок")
        try:
            await send_msg(f"❌ Бот остановлен после {max_restarts} ошибок")
        except:
            pass


if __name__ == "__main__":
    try:
        asyncio.run(main_with_restart())
    except KeyboardInterrupt:
        logger.info("🛑 Бот остановлен пользователем")
    except Exception as e:
        logger.error(f"❌ Критическая ошибка: {e}")
        logger.error(traceback.format_exc())
    finally:
        logger.info("✅ Программа завершена")