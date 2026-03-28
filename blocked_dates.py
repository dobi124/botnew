import json
import os
from datetime import datetime
from typing import Set, List

BLOCKED_DATES_FILE = 'blocked_dates.json'


def load_blocked_dates() -> Set[str]:
    """Загружает заблокированные даты из файла"""
    if os.path.exists(BLOCKED_DATES_FILE):
        try:
            with open(BLOCKED_DATES_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, list):
                    return set(data)
                elif isinstance(data, dict) and 'dates' in data:
                    return set(data['dates'])
        except Exception as e:
            print(f"Ошибка загрузки заблокированных дат: {e}")
    return set()


def save_blocked_dates(dates: Set[str]):
    """Сохраняет заблокированные даты в файл"""
    try:
        data = {
            'dates': sorted(list(dates)),
            'updated': datetime.now().isoformat()
        }
        with open(BLOCKED_DATES_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Ошибка сохранения заблокированных дат: {e}")


def is_date_blocked(date_str: str) -> bool:
    """
    Проверяет, заблокирована ли дата
    date_str может быть в форматах:
    - 'YYYY-MM-DD'
    - 'DD.MM.YYYY'
    """
    dates = load_blocked_dates()

    # Проверяем разные форматы
    if date_str in dates:
        return True

    # Если пришла в формате DD.MM.YYYY, пробуем преобразовать
    try:
        if '.' in date_str:
            d, m, y = date_str.split('.')
            normalized = f"{y}-{m}-{d}"
            if normalized in dates:
                return True
    except:
        pass

    return False


def add_blocked_date(date_str: str) -> bool:
    """Добавляет дату в список заблокированных"""
    # Нормализуем формат даты
    try:
        if '.' in date_str:
            d, m, y = date_str.split('.')
            normalized = f"{y}-{m.zfill(2)}-{d.zfill(2)}"
        else:
            # Ожидаем YYYY-MM-DD
            normalized = date_str

        # Проверяем валидность даты
        datetime.strptime(normalized, '%Y-%m-%d')
    except:
        return False

    dates = load_blocked_dates()
    dates.add(normalized)
    save_blocked_dates(dates)
    return True


def remove_blocked_date(date_str: str) -> bool:
    """Удаляет дату из списка заблокированных"""
    dates = load_blocked_dates()

    if date_str in dates:
        dates.remove(date_str)
        save_blocked_dates(dates)
        return True

    # Проверяем альтернативный формат
    try:
        if '.' in date_str:
            d, m, y = date_str.split('.')
            normalized = f"{y}-{m}-{d}"
            if normalized in dates:
                dates.remove(normalized)
                save_blocked_dates(dates)
                return True
    except:
        pass

    return False


def get_all_blocked_dates() -> List[str]:
    """Возвращает отсортированный список заблокированных дат"""
    dates = load_blocked_dates()
    return sorted(list(dates))


def format_date_for_display(date_str: str) -> str:
    """Преобразует YYYY-MM-DD в DD.MM.YYYY для отображения"""
    try:
        y, m, d = date_str.split('-')
        return f"{d}.{m}.{y}"
    except:
        return date_str