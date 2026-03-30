import aiohttp
import asyncio
import json
import re
from bs4 import BeautifulSoup as bs
import socket
from datetime import datetime
import ssl
import os
import traceback
from dotenv import load_dotenv

from tg_bot_prod import send_msg
from blocked_dates import is_date_blocked

# Загружаем переменные окружения
load_dotenv()

# Конфигурация из .env
PHONE = os.getenv('PHONE')
PASSWORD = os.getenv('PASSWORD')
REQUEST_TIMEOUT = int(os.getenv('REQUEST_TIMEOUT', '30'))
CONNECTION_LIMIT = int(os.getenv('CONNECTION_LIMIT', '1000'))

headers = {
    'accept': '*/*',
    'content-type': 'application/x-www-form-urlencoded; charset=UTF-8',
    'origin': 'https://employee.cleanwhale.de',
    'referer': 'https://employee.cleanwhale.de/login',
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'x-requested-with': 'XMLHttpRequest'
}

TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT, connect=10, sock_read=10)
TOKEN_PATTERN = re.compile(r'data-token="([^"]+)"')

ssl_context = ssl.create_default_context()
ssl_context.check_hostname = False
ssl_context.verify_mode = ssl.CERT_NONE


async def login(session):
    print("🔄 Вход...")
    try:
        async with session.get('https://employee.cleanwhale.de/login', timeout=TIMEOUT) as resp:
            token1 = TOKEN_PATTERN.search(await resp.text()).group(1)

        async with session.post('https://employee.cleanwhale.de/employee/login/sms',
                                headers=headers,
                                timeout=TIMEOUT,
                                data={'action': 'employee.login.sms',
                                      'data': json.dumps({'token': token1, 'phone': PHONE})}) as resp:
            token2 = (await resp.json())['data']['token']

        async with session.post('https://employee.cleanwhale.de/employee/login',
                                headers=headers,
                                timeout=TIMEOUT,
                                data={'action': 'employee.login',
                                      'data': json.dumps(
                                          {'token': token2, 'phone': PHONE, 'password': PASSWORD})}) as resp:
            print("✅ Вход выполнен")
            return True
    except Exception as e:
        print(f"❌ Ошибка входа: {e}")
        return False


async def get_months(session):
    print("📅 Получаем месяцы...")
    try:
        async with session.get('https://employee.cleanwhale.de/orders', timeout=REQUEST_TIMEOUT) as resp:
            soup = bs(await resp.text(), 'html.parser')
            month_links = soup.find('div', class_='month-navigation last').find_all('a')[-3:]

        months = []
        for link in month_links:
            try:
                month_url = link['href']
                if not month_url.startswith('http'):
                    month_url = 'https://employee.cleanwhale.de' + month_url

                year, month_num = map(int, month_url.split('/')[-2:])

                async with session.get(month_url, timeout=REQUEST_TIMEOUT) as resp:
                    token = TOKEN_PATTERN.search(await resp.text()).group(1)
                    months.append({
                        'token': token,
                        'year': str(year),
                        'month': str(month_num).zfill(2)
                    })
            except Exception as e:
                print(f"❌ Ошибка при получении месяца: {e}")
                continue

        print(f"✅ Найдено месяцев: {len(months)}")
        return months
    except Exception as e:
        print(f"❌ Ошибка получения месяцев: {e}")
        return []


async def check_month_counter(session, month):
    """Проверяет есть ли заказы в месяце через navigation"""
    try:
        post_data = {
            'action': 'orders.calendar.navigation',
            'data': json.dumps({
                'token': month['token'],
                'year': month['year'],
                'month': month['month']
            })
        }
        async with session.post('https://employee.cleanwhale.de/orders/calendar',
                                headers=headers,
                                timeout=REQUEST_TIMEOUT,
                                data=post_data) as resp:
            data = await resp.json()
            html = data['data'].get('navigationHtml', '')
            soup = bs(html, 'html.parser')

            # Ищем число заказов в месяце
            month_link = soup.find('a', href=re.compile(f'/orders/calendar/{month["year"]}/{month["month"]}'))
            if month_link:
                number_div = month_link.find('div', class_='number')
                if number_div and number_div.text.strip().isdigit():
                    count = int(number_div.text.strip())
                    if count > 0:
                        print(f"📦 Месяц {month['year']}-{month['month']}: {count} заказов!")
                        return True
        return False
    except Exception as e:
        print(f"❌ Ошибка проверки месяца {month['year']}-{month['month']}: {e}")
        return False


async def get_days_with_orders(session, month):
    """Получает список дней с заказами в месяце"""
    try:
        post_data = {
            'action': 'orders.calendar',
            'data': json.dumps({
                'token': month['token'],
                'year': month['year'],
                'month': month['month']
            })
        }

        async with session.post('https://employee.cleanwhale.de/orders/calendar',
                                headers=headers,
                                timeout=REQUEST_TIMEOUT,
                                data=post_data) as resp:
            data = await resp.json()
            html = data['data'].get('html', '')
            soup = bs(html, 'html.parser')

            # Ищем все дни с total > 0
            days = []
            for day_link in soup.find_all('a', href=True):
                try:
                    total_div = day_link.find('div', class_='total')
                    if total_div and total_div.text.strip().isdigit():
                        total = int(total_div.text.strip())
                        if total > 0:
                            day_url = day_link.get('href')

                            # Извлекаем дату из URL
                            parts = day_url.split('/')
                            day_year = parts[-3]
                            day_month = parts[-2]
                            day_num = parts[-1]

                            days.append({
                                'url': day_url,
                                'year': day_year,
                                'month': day_month,
                                'day': day_num,
                                'total': total
                            })
                            print(f"   📍 День {day_num}.{day_month}: {total} заказов")
                except Exception as e:
                    print(f"   ⚠️ Ошибка при парсинге дня: {e}")
                    continue

            return days
    except Exception as e:
        print(f"❌ Ошибка получения дней для месяца {month['year']}-{month['month']}: {e}")
        return []


async def take_order_by_id(session, order_id, token):
    """Берёт заказ по ID"""
    print(f"   🤝 Берём заказ {order_id}...")
    try:
        take_data = {
            'action': 'order.take',
            'data': json.dumps({
                'token': token,
                'id': order_id,
                'serviceTypeId': '1'
            })
        }
        async with session.post('https://employee.cleanwhale.de/orders/calendar',
                                headers=headers,
                                timeout=REQUEST_TIMEOUT,
                                data=take_data) as resp:
            data = await resp.json()
            print(data)
            if data.get('result') and data.get('data', {}).get('result'):
                print(f"   ✅ Заказ {order_id} взят!")
                return True
            print(f"   ❌ Не удалось взять заказ {order_id}")
            return False
    except Exception as e:
        print(f"   ❌ Ошибка при взятии заказа {order_id}: {e}")
        return False


processed_orders = set()
processed_blocked_dates = set()


async def process_day(session, day_info):
    """Обрабатывает конкретный день - собирает заказы"""
    print(f"\n📅 День: {day_info['year']}-{day_info['month']}-{day_info['day']}")

    # Форматируем дату для отображения
    display_date = f"{day_info['day']}.{day_info['month']}.{day_info['year']}"
    date_to_check = f"{day_info['year']}-{day_info['month']}-{day_info['day']}"

    # === ПРОВЕРКА: Заблокирован ли этот день? ===
    if is_date_blocked(date_to_check):
        # Проверяем, отправляли ли уже сообщение для этой даты
        if date_to_check in processed_blocked_dates:
            print(f"   ⏭️ День {display_date} уже обработан как заблокированный, пропускаем")
            return False

        print(f"   ⛔ День {display_date} ЗАБЛОКИРОВАН пользователем. Проверяем заказы...")

        # Получаем информацию о заказах в заблокированный день (без взятия)
        try:
            async with session.get(day_info['url'], timeout=REQUEST_TIMEOUT) as resp:
                token = TOKEN_PATTERN.search(await resp.text()).group(1)

                post_data = {
                    'action': 'orders.day.available',
                    'data': json.dumps({
                        'token': token,
                        'year': day_info['year'],
                        'month': day_info['month'],
                        'day': day_info['day'],
                        'page': 1
                    })
                }

                async with session.post('https://employee.cleanwhale.de/orders/calendar',
                                        headers=headers,
                                        timeout=REQUEST_TIMEOUT,
                                        data=post_data) as resp2:

                    data = await resp2.json()
                    html = data['data'].get('html', '')

                    if 'no-orders' not in html:
                        # Парсим заказы
                        soup = bs(html, 'html.parser')
                        orders = soup.find_all('div', class_='order', attrs={'data-id': True})

                        if orders:
                            order_count = len(orders)

                            # Формируем сообщение о пропущенных заказах
                            msg = f"⛔ **ЗАБЛОКИРОВАННАЯ ДАТА**\n\n"
                            msg += f"📅 **Дата:** {display_date}\n"
                            msg += f"📦 **Найдено заказов:** {order_count}\n\n"
                            msg += f"❌ **Заказы НЕ ВЗЯТЫ** (дата заблокирована пользователем)\n"

                            # Добавляем информацию о каждом заказе
                            for i, order in enumerate(orders[:5], 1):
                                order_id = order.get('data-id')

                                # Получаем время
                                time_text = "Не указано"
                                time_elem = order.find('div', class_='time')
                                if time_elem:
                                    time_span = time_elem.find('span')
                                    if time_span:
                                        time_text = time_span.text.strip()

                                # Получаем цену
                                amount = 0
                                payments_div = order.find('div', class_='payments')
                                if payments_div:
                                    remuneration_item = payments_div.find('div', class_='remuneration')
                                    if remuneration_item:
                                        value_div = remuneration_item.find('div', class_='value')
                                        if value_div:
                                            value_text = value_div.text.strip()
                                            amount = float(value_text.split()[0].replace(',', '.'))

                                msg += f"\n{i}. 🆔 {order_id} | ⏰ {time_text} | 💰 {amount} EUR"

                            if len(orders) > 5:
                                msg += f"\n\n... и ещё {len(orders) - 5} заказов"

                            print(f"   ⛔ Найдено {order_count} заказов в заблокированный день")
                            await send_msg(msg)

                            # Добавляем заказы в обработанные
                            for order in orders:
                                order_id = order.get('data-id')
                                if order_id:
                                    processed_orders.add(order_id)
                        else:
                            print(f"   ✅ В заблокированный день {display_date} заказов нет")
                    else:
                        print(f"   ✅ В заблокированный день {display_date} заказов нет")

                    # Добавляем дату в обработанные заблокированные даты в любом случае
                    processed_blocked_dates.add(date_to_check)

        except Exception as e:
            error_msg = f"⚠️ Ошибка при проверке заблокированного дня {display_date}: {str(e)[:200]}"
            print(f"   {error_msg}")
            await send_msg(error_msg)
            # При ошибке тоже добавляем дату, чтобы не спамить
            processed_blocked_dates.add(date_to_check)

        return False
    # ================================================

    try:
        async with session.get(day_info['url'], timeout=REQUEST_TIMEOUT) as resp:
            token = TOKEN_PATTERN.search(await resp.text()).group(1)

            post_data = {
                'action': 'orders.day.available',
                'data': json.dumps({
                    'token': token,
                    'year': day_info['year'],
                    'month': day_info['month'],
                    'day': day_info['day'],
                    'page': 1
                })
            }

            async with session.post('https://employee.cleanwhale.de/orders/calendar',
                                    headers=headers,
                                    timeout=REQUEST_TIMEOUT,
                                    data=post_data) as resp2:

                data = await resp2.json()
                html = data['data'].get('html', '')

                if 'no-orders' in html:
                    print("   ❌ Заказов нет")
                    return False

                # Парсим заказы
                soup = bs(html, 'html.parser')
                orders = soup.find_all('div', class_='order', attrs={'data-id': True})

                for order in orders:
                    try:
                        order_id = order.get('data-id')

                        # Пропускаем уже обработанные заказы
                        if order_id in processed_orders:
                            continue

                        # Получаем время
                        time_text = "Не указано"
                        time_elem = order.find('div', class_='time')
                        if time_elem:
                            time_span = time_elem.find('span')
                            if time_span:
                                time_text = time_span.text.strip()

                        # Получаем цену
                        amount = 0
                        payments_div = order.find('div', class_='payments')
                        if payments_div:
                            remuneration_item = payments_div.find('div', class_='remuneration')
                            if remuneration_item:
                                value_div = remuneration_item.find('div', class_='value')
                                if value_div:
                                    value_text = value_div.text.strip()
                                    amount = float(value_text.split()[0].replace(',', '.'))

                        # Формируем базовое сообщение
                        base_msg = f"🆔 Заказ {order_id}\n📅 {display_date}\n⏰ {time_text}\n💰 {amount} EUR"

                        # === ПРОВЕРКА 1: Время заказа (8-22) ===
                        hour = int(time_text.split(':')[0]) if time_text != "Не указано" else 0
                        if hour < 8 or hour > 22:
                            msg = f"{base_msg}\n❌ ЗАКАЗ НЕ ВЗЯТ\n❌ Причина: время {time_text} вне диапазона (8-22)"
                            print(f"   {msg}")
                            await send_msg(msg)
                            processed_orders.add(order_id)
                            continue

                        # === ПРОВЕРКА 2: Вознаграждение не меньше 70 евро ===
                        if amount < 70:
                            msg = f"{base_msg}\n❌ ЗАКАЗ НЕ ВЗЯТ\n❌ Причина: вознаграждение {amount} EUR меньше 70"
                            print(f"   {msg}")
                            await send_msg(msg)
                            processed_orders.add(order_id)
                            continue

                        # === ПРОВЕРКА 3: Наличие своего пылесоса ===
                        has_vacuum = False
                        description_div = order.find('div', class_='description')
                        if description_div:
                            vacuum_div = description_div.find('div', class_='vacuum')
                            if vacuum_div:
                                span = vacuum_div.find('span')
                                if span and ("Eigener Staubsauger vorhanden" in span.text or
                                             "Der Auftrag enthält einen eigenen Staubsauger" in span.text):
                                    has_vacuum = True

                        if not has_vacuum:
                            msg = f"{base_msg}\n❌ ЗАКАЗ НЕ ВЗЯТ\n❌ Причина: нет своего пылесоса"
                            print(f"   {msg}")
                            await send_msg(msg)
                            processed_orders.add(order_id)
                            continue

                        # Если все проверки пройдены - берем заказ
                        msg = f"{base_msg}\n✅ ЗАКАЗ ВЗЯТ!"
                        print(f"   {msg}")

                        if await take_order_by_id(session, order_id, token):
                            await send_msg(msg)
                            processed_orders.add(order_id)

                    except Exception as e:
                        print(f"   ⚠️ Ошибка при обработке заказа: {e}")
                        continue
    except Exception as e:
        error_msg = f"❌ Ошибка при обработке дня {display_date}: {str(e)[:200]}"
        print(f"{error_msg}")
        await send_msg(error_msg)

    return False


async def check_month(session, month):
    """Проверяет месяц и обрабатывает дни с заказами"""
    print(f"\n📆 Месяц: {month['year']}-{month['month']}")

    try:
        # Получаем дни с заказами
        days = await get_days_with_orders(session, month)

        if not days:
            print("   ❌ Нет дней с заказами")
            return False

        # Обрабатываем каждый день
        for day in days:
            try:
                await process_day(session, day)
            except Exception as e:
                print(f"   ⚠️ Ошибка при обработке дня {day['day']}.{day['month']}: {e}")
                continue
    except Exception as e:
        print(f"❌ Ошибка при проверке месяца {month['year']}-{month['month']}: {e}")

    return False


async def main():
    print("=" * 50)
    print("🚀 ЗАПУСК")
    print("=" * 50)

    connector = aiohttp.TCPConnector(
        limit=1000,
        limit_per_host=200,
        ttl_dns_cache=3600,
        ssl=ssl_context,
        force_close=False,
        keepalive_timeout=30
    )

    while True:
        try:
            async with aiohttp.ClientSession(connector=connector) as session:
                if not await login(session):
                    print("❌ Не удалось войти, пробуем снова...")
                    continue

                months = await get_months(session)

                if not months:
                    print("❌ Не удалось получить месяцы, пробуем снова...")
                    continue

                while True:
                    for month in months:
                        try:
                            # Сначала проверяем есть ли заказы в месяце
                            if await check_month_counter(session, month):
                                print(f"\n⚠️ В месяце {month['year']}-{month['month']} есть заказы!")
                                # Если есть - ищем дни и обрабатываем
                                await check_month(session, month)
                        except Exception as e:
                            print(f"⚠️ Ошибка при обработке месяца {month['year']}-{month['month']}: {e}")
                            continue

        except (asyncio.TimeoutError, aiohttp.ClientError, socket.gaierror, ConnectionError) as e:
            print(f"🌐 Ошибка соединения: {e}")
            print("🔄 Перезапуск...")
            await send_msg(f"🔄 Перезапуск после ошибки: {str(e)[:200]}")
            continue
        except KeyboardInterrupt:
            print("\n👋 Остановлено пользователем")
            break
        except Exception as e:
            print(f"❌ Неожиданная ошибка: {e}")
            traceback.print_exc()
            print("🔄 Перезапуск...")
            await send_msg(f"❌ Неожиданная ошибка, перезапуск: {str(e)[:200]}")
            continue


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n👋 Остановлено")