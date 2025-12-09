"""
Модуль для парсинга закупок с сайтов zakupki.lenreg.ru и estore.gz-spb.ru
"""
import requests
from bs4 import BeautifulSoup
import pandas as pd
from datetime import datetime
from typing import List, Dict, Optional
import time
import re
import json
import os
# Ленивая загрузка openai - импортируем только при необходимости
OPENAI_AVAILABLE = None
def _get_openai_client():
    """Ленивая загрузка OpenAI клиента"""
    global OPENAI_AVAILABLE
    if OPENAI_AVAILABLE is None:
        try:
            from openai import OpenAI
            OPENAI_AVAILABLE = OpenAI
            return OpenAI
        except ImportError:
            OPENAI_AVAILABLE = False
            print("Предупреждение: библиотека openai не установлена. Фильтрация по LLM будет недоступна.")
            return None
    elif OPENAI_AVAILABLE is False:
        return None
    else:
        return OPENAI_AVAILABLE
# Playwright больше не используется - работаем через прямые HTTP-запросы


class ZakupkiParser:
    """Класс для парсинга закупок с сайта zakupki.lenreg.ru"""
    
    def _load_config(self):
        """Загружает настройки из config.json"""
        config_path = os.path.join(os.path.dirname(__file__), 'config.json')
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                all_config = json.load(f)
                site_config = all_config.get('zakupki_lenreg', {})
                # Добавляем общее ключевое слово из корня конфига
                site_config['default_query_text'] = all_config.get('default_query_text', 'проектирование')
                return site_config
        except FileNotFoundError:
            print(f"Файл настроек {config_path} не найден, используются значения по умолчанию")
            return {'default_query_text': 'проектирование'}
        except json.JSONDecodeError as e:
            print(f"Ошибка при чтении config.json: {e}, используются значения по умолчанию")
            return {'default_query_text': 'проектирование'}
    
    def __init__(self):
        # Загружаем настройки из config.json
        self.config = self._load_config()
        self.BASE_URL = self.config.get('base_url', 'https://zakupki.lenreg.ru')
        self.SEARCH_URL = self.config.get('search_url', '/Search/NewRequests')
        self.default_params = self.config.get('default_params', {})
        # Поддерживаем как строку, так и список ключевых слов
        default_query = self.config.get('default_query_text', 'проектирование')
        if isinstance(default_query, list):
            self.default_query_text = default_query
        else:
            self.default_query_text = [default_query] if default_query else ['проектирование']
        
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        })
        
        # Загружаем настройки LLM фильтра
        self._load_llm_config()
        
        # Кэш для результатов LLM проверки (ключ - описание, значение - результат)
        self.llm_cache = {}
        self.llm_cache_hits = 0  # Счетчик попаданий в кэш
        self.llm_cache_misses = 0  # Счетчик промахов кэша
    
    def _load_llm_config(self):
        """Загружает настройки LLM фильтра из config.json"""
        config_path = os.path.join(os.path.dirname(__file__), 'config.json')
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                all_config = json.load(f)
                llm_config = all_config.get('llm_filter', {})
                OpenAI = _get_openai_client()
                self.llm_enabled = llm_config.get('enabled', False) and OpenAI is not None
                if self.llm_enabled:
                    self.llm_client = OpenAI(
                        api_key=llm_config.get('api_key', ''),
                        base_url=llm_config.get('base_url', 'https://foundation-models.api.cloud.ru/v1')
                    )
                    self.llm_model = llm_config.get('model', 'openai/gpt-oss-120b')
                    self.llm_max_tokens = llm_config.get('max_tokens', 10)
                    self.llm_temperature = llm_config.get('temperature', 0.1)
                    self.llm_timeout = llm_config.get('timeout', 120)  # Таймаут по умолчанию 120 секунд
                    self.llm_max_retries = llm_config.get('max_retries', 2)  # Количество попыток
                    self.llm_retry_delay = llm_config.get('retry_delay', 2)  # Задержка между попытками в секундах
                else:
                    self.llm_client = None
        except Exception as e:
            print(f"Ошибка при загрузке настроек LLM: {e}")
            self.llm_enabled = False
            self.llm_client = None
    
    def check_description_with_llm(self, description: str) -> bool:
        """
        Проверяет описание закупки через LLM на наличие требования разработки проектной документации.
        Возвращает True, если требование есть, False - если нет.
        Использует кэш для избежания повторных запросов к LLM для одинаковых описаний.
        """
        if not self.llm_enabled or not self.llm_client or not description:
            # Если LLM фильтр отключен или описание пустое, пропускаем проверку
            return True
        
        # Нормализуем описание для кэша (обрезаем до 2000 символов и убираем лишние пробелы)
        description_normalized = description[:2000].strip()
        
        # Проверяем кэш
        if hasattr(self, 'llm_cache') and description_normalized in self.llm_cache:
            cached_result = self.llm_cache[description_normalized]
            if hasattr(self, 'llm_cache_hits'):
                self.llm_cache_hits += 1
            print(f"[LLM] Использован кэш для описания (результат: {'да' if cached_result else 'нет'})")
            return cached_result
        
        # Увеличиваем счетчик промахов кэша
        if hasattr(self, 'llm_cache_misses'):
            self.llm_cache_misses += 1
        
        # Формируем запрос к LLM
        prompt = f"""Проанализируй следующее описание закупки и ответь одним словом: "да" или "нет".

Содержит ли описание требование разработки проектной документации (проектирования, проектных работ, проектной документации)?

Описание закупки:
{description_normalized}

Ответ (только "да" или "нет"):"""

        # Пытаемся выполнить запрос с повторными попытками
        for attempt in range(self.llm_max_retries + 1):
            try:
                if attempt > 0:
                    print(f"[LLM] Попытка {attempt + 1} из {self.llm_max_retries + 1}...")
                    time.sleep(self.llm_retry_delay)
                
                print(f"[LLM] Отправка запроса к LLM (таймаут: {self.llm_timeout}с)...")
                response = self.llm_client.chat.completions.create(
                    model=self.llm_model,
                    max_tokens=self.llm_max_tokens,
                    temperature=self.llm_temperature,
                    timeout=float(self.llm_timeout),  # Используем таймаут из конфига
                    messages=[
                        {
                            "role": "user",
                            "content": prompt
                        }
                    ]
                )
                
                # Проверяем, что ответ не пустой
                if not response or not response.choices or len(response.choices) == 0:
                    print("[LLM] Пустой ответ от LLM, пропускаем фильтр")
                    if hasattr(self, 'llm_cache'):
                        self.llm_cache[description_normalized] = True
                    return True
                
                content = response.choices[0].message.content
                if content is None:
                    print("[LLM] Ответ от LLM равен None, пропускаем фильтр")
                    if hasattr(self, 'llm_cache'):
                        self.llm_cache[description_normalized] = True
                    return True
                
                answer = content.strip().lower()
                print(f"[LLM] Получен ответ: {answer}")
                
                # Проверяем ответ
                result = 'да' in answer or 'yes' in answer
                
                # Сохраняем результат в кэш
                if hasattr(self, 'llm_cache'):
                    self.llm_cache[description_normalized] = result
                
                return result
                    
            except KeyboardInterrupt:
                # При прерывании пользователем (Ctrl+C) пробрасываем исключение выше
                print("\n[LLM] Запрос к LLM прерван пользователем")
                raise
            except Exception as e:
                error_msg = str(e)
                print(f"[LLM] Ошибка при попытке {attempt + 1}: {error_msg}")
                
                # Если это последняя попытка, пропускаем фильтр и сохраняем в кэш как True
                if attempt >= self.llm_max_retries:
                    print(f"[LLM] Все попытки исчерпаны, пропускаем фильтр для этой закупки")
                    if hasattr(self, 'llm_cache'):
                        self.llm_cache[description_normalized] = True
                    return True
                # Иначе продолжаем попытки
                continue
        
        # Если дошли сюда, значит все попытки не удались, сохраняем в кэш как True
        if hasattr(self, 'llm_cache'):
            self.llm_cache[description_normalized] = True
        return True
    
    def fetch_page(self, url: str) -> BeautifulSoup:
        """Получает HTML страницу и возвращает BeautifulSoup объект"""
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
            response.encoding = 'utf-8'
            return BeautifulSoup(response.text, 'lxml')
        except requests.RequestException as e:
            print(f"Ошибка при запросе к {url}: {e}")
            raise
    
    def parse_purchase_item(self, item_element) -> Dict:
        """Парсит один элемент закупки из HTML"""
        purchase_data = {}
        
        try:
            # Получаем весь текст элемента для анализа
            item_text = item_element.get_text(separator='\n', strip=True)
            lines = [line.strip() for line in item_text.split('\n') if line.strip()]
            
            # Номер закупки (ищем паттерн цифры-цифрыLO)
            # Сначала ищем в h4 (обычно там заголовок с номером)
            title_elem = item_element.find('h4')
            if title_elem:
                h4_text = title_elem.get_text(strip=True)
                match = re.search(r'(\d+-\d+LO|\d+-LO)', h4_text)
                if match:
                    purchase_data['Номер'] = match.group(1)
                    # Описание может быть в h4 после номера
                    desc_part = h4_text.split(match.group(1))[-1].strip()
                    if len(desc_part) > 20:
                        purchase_data['Описание'] = desc_part[:500]
            
            # Если не нашли номер в h4, ищем в тексте элемента
            if 'Номер' not in purchase_data:
                for line in lines:
                    match = re.search(r'(\d+-\d+LO|\d+-LO)', line)
                    if match:
                        purchase_data['Номер'] = match.group(1)
                        # Если в этой же строке есть описание после номера
                        desc_part = line.split(match.group(1))[-1].strip()
                        if len(desc_part) > 20:
                            purchase_data['Описание'] = desc_part[:500]
                        break
            
            # Если все еще не нашли, ищем в ссылках
            if 'Номер' not in purchase_data:
                all_links = item_element.find_all('a', href=True)
                for link_elem in all_links:
                    href = link_elem.get('href', '')
                    # Ищем номер в URL
                    match = re.search(r'(\d+-\d+LO|\d+-LO)', href)
                    if match:
                        purchase_data['Номер'] = match.group(1)
                        break
            
            # Ищем ссылку на страницу закупки (документацию)
            # Обычно ссылка находится в h4 или в родительском элементе
            link = None
            
            # Ищем ссылку в h4
            title_elem = item_element.find('h4')
            if title_elem:
                link_elem = title_elem.find('a', href=True)
                if link_elem:
                    link = link_elem.get('href')
            
            # Если не нашли в h4, ищем все ссылки в элементе закупки
            if not link:
                # Ищем ссылки на страницы закупок
                all_links = item_element.find_all('a', href=True)
                for link_elem in all_links:
                    href = link_elem.get('href', '')
                    # Проверяем, что это ссылка на закупку (различные форматы)
                    if any(pattern in href for pattern in ['/Request/Details', '/Search/Details', '/ProductRequestGroup/Index', '/ProductRequestGroup']):
                        link = href
                        break
                    # Или ссылка содержит номер закупки
                    if purchase_data.get('Номер') and purchase_data['Номер'] in href:
                        link = href
                        break
            
            # Если ссылка относительная, делаем её абсолютной
            if link:
                if link.startswith('/'):
                    link = f"{self.BASE_URL}{link}"
                elif not link.startswith('http'):
                    link = f"{self.BASE_URL}/{link}"
                purchase_data['Ссылка на документацию'] = link
            else:
                # Если не нашли ссылку, но есть номер закупки, формируем ссылку по шаблону
                if purchase_data.get('Номер'):
                    # Пытаемся сформировать ссылку на страницу закупки
                    # Пробуем разные форматы ссылок
                    # Сначала пробуем /ProductRequestGroup/Index/{номер без -LO}
                    number_without_lo = purchase_data['Номер'].split('-LO')[0] if '-LO' in purchase_data['Номер'] else purchase_data['Номер']
                    purchase_data['Ссылка на документацию'] = f"{self.BASE_URL}/ProductRequestGroup/Index/{number_without_lo}"
            
            # Ищем информацию по ключевым словам в тексте
            for i, line in enumerate(lines):
                # Срок (заменяет "Дата публикации")
                # Сначала ищем информацию о сроке выполнения работ
                if any(keyword in line for keyword in ['Срок выполнения', 'выполнения работ', 'оказания услуг', 'поставки товаров', 'Срок выполнения работ']):
                    # Извлекаем срок из строки
                    date_match = re.search(r'(\d{1,2}\s+\w+\s+\d{4}\s+г\.\s+\d{1,2}:\d{2})', line)
                    if date_match:
                        purchase_data['Срок'] = date_match.group(1)
                    elif i + 1 < len(lines):
                        purchase_data['Срок'] = lines[i + 1]
                    else:
                        parts = line.split(':')
                        if len(parts) > 1:
                            purchase_data['Срок'] = parts[-1].strip()
                
                # Если не нашли срок выполнения, используем дату публикации как запасной вариант
                if 'Срок' not in purchase_data:
                    if 'Дата публикации:' in line:
                        # Извлекаем дату из строки
                        date_match = re.search(r'(\d{1,2}\s+\w+\s+\d{4}\s+г\.\s+\d{1,2}:\d{2})', line)
                        if date_match:
                            purchase_data['Срок'] = date_match.group(1)
                        elif i + 1 < len(lines):
                            purchase_data['Срок'] = lines[i + 1]
                        else:
                            parts = line.split(':')
                            if len(parts) > 1:
                                purchase_data['Срок'] = parts[-1].strip()
                
                # Срок окончания подачи оферт
                if 'Срок окончания подачи оферт:' in line or 'окончания подачи оферт:' in line:
                    date_match = re.search(r'(\d{1,2}\s+\w+\s+\d{4}\s+г\.\s+\d{1,2}:\d{2})', line)
                    if date_match:
                        purchase_data['Срок окончания подачи оферт'] = date_match.group(1)
                    elif i + 1 < len(lines):
                        purchase_data['Срок окончания подачи оферт'] = lines[i + 1]
                    else:
                        parts = line.split(':')
                        if len(parts) > 1:
                            purchase_data['Срок окончания подачи оферт'] = parts[-1].strip()
                
                # Стоимость
                if 'Стоимость' in line:
                    # Ищем паттерн стоимости: цифры, пробелы, запятые, точка, "руб"
                    cost_match = re.search(r'([\d\s,]+\.?\d*)\s*руб', line)
                    if cost_match:
                        purchase_data['Стоимость'] = cost_match.group(1).strip() + ' руб.'
                    elif i + 1 < len(lines) and 'руб' in lines[i + 1]:
                        purchase_data['Стоимость'] = lines[i + 1]
                    else:
                        # Пытаемся извлечь из той же строки после "Стоимость"
                        parts = line.split('Стоимость')
                        if len(parts) > 1:
                            cost_text = parts[-1].strip()
                            cost_match = re.search(r'([\d\s,]+\.?\d*)\s*руб', cost_text)
                            if cost_match:
                                purchase_data['Стоимость'] = cost_match.group(1).strip() + ' руб.'
                
                # Альтернативный поиск стоимости (может быть отдельной строкой)
                if 'Стоимость' not in purchase_data and re.search(r'[\d\s,]+\.?\d*\s*руб', line):
                    # Проверяем, что это не часть другой информации
                    if 'Дата' not in line and 'Срок' not in line:
                        cost_match = re.search(r'([\d\s,]+\.?\d*)\s*руб', line)
                        if cost_match:
                            purchase_data['Стоимость'] = cost_match.group(1).strip() + ' руб.'
                
                # Заказчик (обычно длинная строка с названием организации)
                if any(keyword in line for keyword in ['Муниципальное', 'ГОСУДАРСТВЕННОЕ', 'УЧРЕЖДЕНИЕ', 'ОБЛАСТИ', 'КАЗЕННОЕ']):
                    if len(line) > 15 and 'Заказчик' not in purchase_data:
                        purchase_data['Заказчик'] = line
            
            # Статус (Срочная закупка, Активная)
            status_keywords = ['Срочная закупка', 'Активная', 'Срочная', 'Активна']
            statuses = []
            for line in lines:
                for keyword in status_keywords:
                    if keyword in line:
                        statuses.append(keyword)
                        break
            if statuses:
                purchase_data['Статус'] = ', '.join(set(statuses))
            
            # Если не нашли описание, берем первый длинный текст после номера
            if 'Описание' not in purchase_data:
                # Ищем первый параграф или div с достаточным количеством текста
                desc_elem = item_element.find(['p', 'div'], string=lambda x: x and len(str(x).strip()) > 30)
                if desc_elem:
                    desc_text = desc_elem.get_text(strip=True)
                    if 'Срок выполнения' not in desc_text and 'Стоимость' not in desc_text:
                        purchase_data['Описание'] = desc_text[:500]
                else:
                    # Берем текст между номером и первой датой
                    full_text = item_element.get_text(separator=' ', strip=True)
                    if purchase_data.get('Номер'):
                        parts = full_text.split(purchase_data['Номер'], 1)
                        if len(parts) > 1:
                            desc_candidate = parts[1].split('Срок выполнения')[0].strip()
                            if len(desc_candidate) > 20:
                                purchase_data['Описание'] = desc_candidate[:500]
            
        except Exception as e:
            print(f"Ошибка при парсинге элемента закупки: {e}")
            import traceback
            traceback.print_exc()
        
        return purchase_data
    
    def parse_purchase_page(self, purchase_url: str) -> Dict:
        """Парсит страницу отдельной закупки для извлечения срока выполнения работ и срока исполнения контракта"""
        page_data = {}  # Инициализируем до try, чтобы избежать UnboundLocalError при ошибке в fetch_page
        try:
            soup = self.fetch_page(purchase_url)
            
            # Получаем весь текст страницы
            page_text = soup.get_text(separator='\n', strip=True)
            lines = [line.strip() for line in page_text.split('\n') if line.strip()]
            
            # Ищем информацию о сроке выполнения работ
            keywords = [
                'Срок выполнения работ',
                'Срок выполнения',
                'Срок оказания услуг',
                'Срок поставки товаров',
                'выполнения работ',
                'оказания услуг',
                'поставки товаров'
            ]
            
            date_patterns = [
                r'(\d{1,2}\s+\w+\s+\d{4}\s+г\.)',
                r'(\d{1,2}\.\d{1,2}\.\d{4})',
                r'(\d{1,2}\s+\w+\s+\d{4})',
                r'(\d{4}-\d{2}-\d{2})',
            ]
            
            # Поиск срока исполнения контракта из таблицы
            # Ищем строку таблицы с текстом "Срок выполнения работ, оказания услуг, поставки товаров"
            contract_period_text = "Срок выполнения работ, оказания услуг, поставки товаров"
            
            # Ищем все таблицы на странице
            tables = soup.find_all('table')
            for table in tables:
                # Ищем все строки таблицы
                rows = table.find_all('tr')
                for row in rows:
                    row_text = row.get_text(strip=True)
                    # Проверяем, содержит ли строка нужный текст
                    if contract_period_text in row_text:
                        # Нашли нужную строку, извлекаем значение
                        # Обычно значение находится в следующей ячейке (td) или в той же строке
                        cells = row.find_all(['td', 'th'])
                        for i, cell in enumerate(cells):
                            cell_text = cell.get_text(strip=True)
                            if contract_period_text in cell_text:
                                # Значение может быть в следующей ячейке
                                if i + 1 < len(cells):
                                    value_cell = cells[i + 1]
                                    value_text = value_cell.get_text(strip=True)
                                    # Ищем дату в тексте ячейки
                                    for pattern in date_patterns:
                                        date_match = re.search(pattern, value_text)
                                        if date_match:
                                            page_data['Срок исполнения контракта'] = date_match.group(1)
                                            break
                                    # Если не нашли дату, берем весь текст ячейки
                                    if 'Срок исполнения контракта' not in page_data and value_text:
                                        page_data['Срок исполнения контракта'] = value_text
                                # Также проверяем саму ячейку на наличие даты после текста
                                if 'Срок исполнения контракта' not in page_data:
                                    # Ищем дату в тексте всей строки после ключевого текста
                                    after_text = row_text.split(contract_period_text, 1)
                                    if len(after_text) > 1:
                                        after_part = after_text[1].strip()
                                        for pattern in date_patterns:
                                            date_match = re.search(pattern, after_part)
                                            if date_match:
                                                page_data['Срок исполнения контракта'] = date_match.group(1)
                                                break
                                        # Если не нашли дату, берем текст после двоеточия или просто следующий текст
                                        if 'Срок исполнения контракта' not in page_data:
                                            # Убираем лишние символы и пробелы
                                            clean_text = re.sub(r'^[:\s\-]+', '', after_part)
                                            if clean_text:
                                                page_data['Срок исполнения контракта'] = clean_text[:100]  # Ограничиваем длину
                                break
                        break
                if 'Срок исполнения контракта' in page_data:
                    break
            
            # Если не нашли в таблице, используем альтернативный поиск по тексту
            if 'Срок исполнения контракта' not in page_data:
                for i, line in enumerate(lines):
                    if contract_period_text in line:
                        # Ищем дату в этой строке или следующих
                        for pattern in date_patterns:
                            date_match = re.search(pattern, line)
                            if date_match:
                                page_data['Срок исполнения контракта'] = date_match.group(1)
                                break
                        
                        if 'Срок исполнения контракта' not in page_data:
                            # Проверяем следующие строки
                            for j in range(i + 1, min(i + 5, len(lines))):
                                for pattern in date_patterns:
                                    date_match = re.search(pattern, lines[j])
                                    if date_match:
                                        page_data['Срок исполнения контракта'] = date_match.group(1)
                                        break
                                if 'Срок исполнения контракта' in page_data:
                                    break
                        
                        # Если нашли строку, но не нашли дату, берем текст после ключевого текста
                        if 'Срок исполнения контракта' not in page_data:
                            parts = line.split(contract_period_text, 1)
                            if len(parts) > 1:
                                after_text = parts[1].strip()
                                # Убираем двоеточие и лишние символы
                                after_text = re.sub(r'^[:\s\-]+', '', after_text)
                                if after_text:
                                    page_data['Срок исполнения контракта'] = after_text[:100]
                        break
            
            # Поиск срока выполнения работ (оставляем старую логику)
            for i, line in enumerate(lines):
                # Поиск срока выполнения работ
                for keyword in keywords:
                    if keyword in line:
                        for pattern in date_patterns:
                            date_match = re.search(pattern, line)
                            if date_match:
                                page_data['Срок'] = date_match.group(1)
                                break
                        
                        if 'Срок' not in page_data:
                            # Если не нашли дату в той же строке, проверяем следующие строки
                            for j in range(i + 1, min(i + 5, len(lines))):
                                for pattern in date_patterns:
                                    date_match = re.search(pattern, lines[j])
                                    if date_match:
                                        page_data['Срок'] = date_match.group(1)
                                        break
                                if 'Срок' in page_data:
                                    break
                        
                        # Если нашли ключевое слово, но не нашли дату, берем текст после двоеточия
                        if 'Срок' not in page_data and ':' in line:
                            parts = line.split(':')
                            if len(parts) > 1:
                                page_data['Срок'] = parts[-1].strip()
                        break
            
            # Альтернативный поиск по HTML структуре для срока выполнения работ
            for elem in soup.find_all(['div', 'span', 'td', 'p']):
                text = elem.get_text(strip=True)
                
                # Поиск срока выполнения работ
                for keyword in keywords:
                    if keyword in text:
                        for pattern in date_patterns:
                            date_match = re.search(pattern, text)
                            if date_match:
                                if 'Срок' not in page_data:
                                    page_data['Срок'] = date_match.group(1)
                                break
                        
                        # Проверяем соседние элементы
                        if 'Срок' not in page_data:
                            parent = elem.find_parent()
                            if parent:
                                parent_text = parent.get_text(strip=True)
                                for pattern in date_patterns:
                                    date_match = re.search(pattern, parent_text)
                                    if date_match:
                                        page_data['Срок'] = date_match.group(1)
                                        break
                        break
            
            # Поиск контактной информации
            contact_info_parts = []
            
            # Паттерны для поиска
            phone_pattern = r'(\+?[78]?\s?\(?\d{3,4}\)?\s?\d{2,3}[\s\-]?\d{2}[\s\-]?\d{2}[\s\-]?\d{0,2})'
            email_pattern = r'([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})'
            
            # Ключевые слова для поиска контактного лица
            contact_keywords = [
                'Контактное лицо', 'Ответственное лицо', 'Контакт', 
                'ФИО', 'Фамилия', 'Имя', 'Отчество', 'Ответственный',
                'Специалист', 'Менеджер', 'Координатор'
            ]
            
            # Поиск в таблицах
            for table in soup.find_all('table'):
                rows = table.find_all('tr')
                for row in rows:
                    row_text = row.get_text(strip=True)
                    cells = row.find_all(['td', 'th'])
                    
                    for i, cell in enumerate(cells):
                        cell_text = cell.get_text(strip=True)
                        
                        # Ищем контактное лицо
                        for keyword in contact_keywords:
                            if keyword.lower() in cell_text.lower():
                                # Значение может быть в следующей ячейке или в той же
                                if i + 1 < len(cells):
                                    value_cell = cells[i + 1]
                                    value_text = value_cell.get_text(strip=True)
                                    if value_text and len(value_text) > 2 and len(value_text) < 100:
                                        contact_info_parts.append(f"Контакт: {value_text}")
                                        break
                                # Или в той же ячейке после ключевого слова
                                parts = cell_text.split(keyword, 1)
                                if len(parts) > 1:
                                    after_text = parts[1].strip().split('\n')[0].strip()
                                    if after_text and len(after_text) > 2 and len(after_text) < 100:
                                        contact_info_parts.append(f"Контакт: {after_text}")
                                        break
                        
                        # Ищем телефон
                        phone_match = re.search(phone_pattern, cell_text)
                        if phone_match:
                            phone = phone_match.group(1).strip()
                            if phone not in [p.split(': ')[1] if ': ' in p else '' for p in contact_info_parts]:
                                contact_info_parts.append(f"Тел: {phone}")
                        
                        # Ищем email
                        email_match = re.search(email_pattern, cell_text)
                        if email_match:
                            email = email_match.group(1).strip()
                            if email not in [e.split(': ')[1] if ': ' in e else '' for e in contact_info_parts]:
                                contact_info_parts.append(f"Email: {email}")
            
            # Поиск в тексте страницы
            for i, line in enumerate(lines):
                # Ищем контактное лицо
                for keyword in contact_keywords:
                    if keyword.lower() in line.lower():
                        # Извлекаем текст после ключевого слова
                        parts = re.split(keyword, line, flags=re.IGNORECASE)
                        if len(parts) > 1:
                            after_text = parts[1].strip()
                            # Убираем двоеточие и лишние символы
                            after_text = re.sub(r'^[:\s\-]+', '', after_text)
                            # Берем до первого переноса строки или до следующего ключевого слова
                            after_text = after_text.split('\n')[0].split(',')[0].strip()
                            if after_text and len(after_text) > 2 and len(after_text) < 100:
                                if not any(f"Контакт: {after_text}" in p for p in contact_info_parts):
                                    contact_info_parts.append(f"Контакт: {after_text}")
                        # Также проверяем следующую строку
                        if i + 1 < len(lines):
                            next_line = lines[i + 1].strip()
                            if next_line and len(next_line) > 2 and len(next_line) < 100 and not any(char.isdigit() for char in next_line[:3]):
                                if not any(f"Контакт: {next_line}" in p for p in contact_info_parts):
                                    contact_info_parts.append(f"Контакт: {next_line}")
                        break
                
                # Ищем телефон
                phone_match = re.search(phone_pattern, line)
                if phone_match:
                    phone = phone_match.group(1).strip()
                    if not any(f"Тел: {phone}" in p for p in contact_info_parts):
                        contact_info_parts.append(f"Тел: {phone}")
                
                # Ищем email
                email_match = re.search(email_pattern, line)
                if email_match:
                    email = email_match.group(1).strip()
                    if not any(f"Email: {email}" in p for p in contact_info_parts):
                        contact_info_parts.append(f"Email: {email}")
            
            # Объединяем всю контактную информацию
            if contact_info_parts:
                page_data['Информация о контактном лице'] = '; '.join(contact_info_parts)
            
        except Exception as e:
            print(f"Ошибка при парсинге страницы закупки {purchase_url}: {e}")
        
        return page_data
    
    def parse_search_results(self, query_params: Dict) -> List[Dict]:
        """Парсит результаты поиска закупок"""
        url = f"{self.BASE_URL}{self.SEARCH_URL}"
        
        purchases = []
        # Получаем номер страницы и конвертируем в int, так как в query_params все значения - строки
        page = int(query_params.get('Page', 1))
        max_pages = 10
        
        while page <= max_pages:
            params = query_params.copy()
            params['Page'] = str(page)  # Для запроса конвертируем обратно в строку
            
            print(f"[zakupki.lenreg.ru] Парсинг страницы {page}...")
            try:
                response = self.session.get(url, params=params, timeout=30)
                response.raise_for_status()
                response.encoding = 'utf-8'
                soup = BeautifulSoup(response.text, 'lxml')
            except requests.RequestException as e:
                print(f"[zakupki.lenreg.ru] ОШИБКА при запросе страницы {page}: {e}")
                import traceback
                traceback.print_exc()
                break
            
            # Ищем все элементы закупок по структуре HTML
            purchase_items = []
            seen_items = set()  # Для отслеживания уже найденных элементов
            
            # Сохраняем HTML для отладки на первой странице
            if page == 1:
                with open('debug_lenreg_page.html', 'w', encoding='utf-8') as f:
                    f.write(soup.prettify())
                print("[zakupki.lenreg.ru] HTML страницы сохранен в debug_lenreg_page.html для отладки")
            
            # Стратегия 1: Ищем все h4 элементы с номерами закупок (формат: цифры-цифрыLO)
            h4_elements = soup.find_all('h4')
            
            for h4 in h4_elements:
                text = h4.get_text(strip=True)
                # Проверяем паттерн номера закупки: цифры-цифрыLO или просто цифры-LO
                if text and (re.search(r'\d+-\d+LO', text) or re.search(r'\d+-LO', text) or '-LO' in text):
                    # Находим родительский контейнер
                    parent = h4.find_parent(['div', 'li', 'article', 'section', 'tr'])
                    if parent:
                        # Поднимаемся вверх по дереву, чтобы найти контейнер с полной информацией
                        best_parent = parent
                        max_text_length = len(parent.get_text())
                        
                        # Ищем контейнер с максимальным количеством информации, но не слишком большой
                        for _ in range(5):  # Ограничиваем глубину поиска
                            next_parent = parent.find_parent(['div', 'li', 'article', 'section', 'tr', 'td'])
                            if not next_parent:
                                break
                            next_text = next_parent.get_text()
                            # Если новый родитель содержит больше информации и не слишком большой
                            if len(next_text) > max_text_length and len(next_text) < 5000:
                                best_parent = next_parent
                                max_text_length = len(next_text)
                            parent = next_parent
                        
                        # Проверяем, что контейнер содержит достаточно информации
                        if len(best_parent.get_text()) > 100:
                            item_id = id(best_parent)
                            if item_id not in seen_items:
                                purchase_items.append(best_parent)
                                seen_items.add(item_id)
            
            # Стратегия 2: Ищем ссылки на закупки (различные форматы)
            links = soup.find_all('a', href=re.compile(r'/Request/Details|/Search/Details|/ProductRequestGroup/Index|/ProductRequestGroup'))
            
            for link in links:
                href = link.get('href', '')
                # Проверяем, что ссылка содержит номер закупки
                if re.search(r'\d+-\d+LO|\d+-LO', href) or re.search(r'\d+-\d+LO|\d+-LO', link.get_text()):
                    parent = link.find_parent(['div', 'li', 'article', 'section', 'tr', 'td'])
                    if parent:
                        # Ищем контейнер с полной информацией
                        for _ in range(3):
                            if len(parent.get_text()) > 100:
                                item_id = id(parent)
                                if item_id not in seen_items:
                                    purchase_items.append(parent)
                                    seen_items.add(item_id)
                                    break
                            next_parent = parent.find_parent(['div', 'li', 'article', 'section', 'tr', 'td'])
                            if not next_parent:
                                break
                            parent = next_parent
            
            # Стратегия 3: Ищем элементы с номером закупки и стоимостью
            if len(purchase_items) < 5:  # Если нашли мало, пробуем дополнительные стратегии
                # Ищем div, содержащие номер закупки и стоимость
                all_divs = soup.find_all('div')
                for div in all_divs:
                    div_text = div.get_text()
                    # Проверяем, содержит ли div номер закупки и стоимость
                    if re.search(r'\d+-\d+LO|\d+-LO', div_text) and ('руб' in div_text or 'Стоимость' in div_text):
                        # Проверяем, что это не слишком большой контейнер (не вся страница)
                        if 100 < len(div_text) < 5000:
                            item_id = id(div)
                            if item_id not in seen_items:
                                purchase_items.append(div)
                                seen_items.add(item_id)
                                if len(purchase_items) >= 20:  # Ограничиваем количество проверок
                                    break
            
            if not purchase_items:
                break
            
            page_purchases = []
            # Примечание: не выполняем дополнительную фильтрацию по тексту,
            # так как API уже вернул результаты по запросу QueryText.
            # Если закупка вернулась в результатах поиска, значит она соответствует запросу.
            
            for idx, item in enumerate(purchase_items, 1):
                purchase_data = self.parse_purchase_item(item)
                
                if not purchase_data or not purchase_data.get('Номер'):
                    continue
                
                # Если есть ссылка на страницу закупки, парсим её для получения срока выполнения работ и срока исполнения контракта
                if purchase_data.get('Ссылка на документацию'):
                    purchase_url = purchase_data['Ссылка на документацию']  # Сохраняем ссылку на страницу закупки
                    page_data = self.parse_purchase_page(purchase_url)
                    # Обновляем срок выполнения работ, если нашли на странице
                    if 'Срок' in page_data:
                        purchase_data['Срок'] = page_data['Срок']
                    # Добавляем срок исполнения контракта, если нашли на странице
                    if 'Срок исполнения контракта' in page_data:
                        purchase_data['Срок исполнения контракта'] = page_data['Срок исполнения контракта']
                    # Добавляем контактную информацию, если нашли на странице
                    if 'Информация о контактном лице' in page_data:
                        purchase_data['Информация о контактном лице'] = page_data['Информация о контактном лице']
                    time.sleep(0.5)  # Небольшая задержка между запросами
                
                # Фильтрация по описанию через LLM
                description = purchase_data.get('Описание', '')
                if description and not self.check_description_with_llm(description):
                    print(f"[zakupki.lenreg.ru] Закупка {purchase_data.get('Номер')} исключена: не содержит требования разработки проектной документации")
                    continue
                
                purchase_data['Дата парсинга'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                purchase_data['Источник'] = 'zakupki.lenreg.ru'
                page_purchases.append(purchase_data)
            
            if not page_purchases:
                break
            
            purchases.extend(page_purchases)
            
            # Проверяем, есть ли следующая страница
            next_page_link = soup.find('a', string=lambda x: x and ('Следующая' in str(x) or '>' in str(x) or 'Next' in str(x)))
            pagination = soup.find_all('a', href=lambda x: x and 'Page=' in str(x))
            
            if not next_page_link and page >= 1:
                # Если нашли меньше элементов, чем запрашивали, значит это последняя страница
                # Конвертируем Take в int, так как в query_params все значения - строки
                take_value = int(query_params.get('Take', 20))
                if len(page_purchases) < take_value:
                    break
            
            page += 1
            time.sleep(1)  # Задержка между запросами
        
        return purchases
    
    def search_purchases(self, query_text: str = None, 
                        page: int = 1, 
                        take: int = 20,
                        urgent: bool = False,
                        only_proposal_requests: bool = False,
                        only_requests: bool = False,
                        only_archive: bool = False,
                        offer_submission_is_active: bool = False,
                        date_from: str = None) -> pd.DataFrame:
        """
        Выполняет поиск закупок и возвращает DataFrame
        
        Args:
            query_text: Текст для поиска
            page: Номер страницы
            take: Количество элементов на странице
            urgent: Только срочные закупки
            only_proposal_requests: Только запросы предложений
            only_requests: Только запросы
            only_archive: Показывать архивные
            offer_submission_is_active: Активна подача оферт
            date_from: Дата начала фильтрации в формате "MM/DD/YYYY HH:MM:SS" или datetime объект
        """
        # Используем значение из конфига, если query_text не указан
        if query_text is None:
            query_text = self.default_query_text
        
        # Поддерживаем как строку, так и список ключевых слов
        if isinstance(query_text, str):
            query_list = [query_text]
        elif isinstance(query_text, list):
            query_list = query_text
        else:
            query_list = ['проектирование']
        
        # Выполняем поиск для каждого ключевого слова и объединяем результаты
        all_purchases = []
        seen_numbers = set()  # Для исключения дубликатов по номеру закупки
        
        for query in query_list:
            # Формируем параметры запроса из настроек и переданных значений
            # Булевы значения конвертируем в строки "True"/"False" с заглавной буквы
            params = {
                'Page': str(page),
                'Take': str(take),
                'Field': 'LastChange',
                'Direction': 'Desc',
                'QueryText': query,
                'Urgent': 'True' if urgent else 'False',
                'OnlyProposalRequests': 'True' if only_proposal_requests else 'False',
                'OnlyRequests': 'True' if only_requests else 'False',
                'OnlyArchive': 'True' if only_archive else 'False',
                'OfferSubmissionIsActive': 'True' if offer_submission_is_active else 'False'
            }
            
            # Добавляем параметр DateFrom, если указан
            if date_from:
                # Если передан datetime объект, конвертируем в строку
                if isinstance(date_from, datetime):
                    date_from_str = date_from.strftime('%m/%d/%Y %H:%M:%S')
                else:
                    # Если передан строкой, проверяем формат
                    date_from_str = date_from
                params['DateFrom'] = date_from_str
            
            try:
                purchases = self.parse_search_results(params)
                # Добавляем только уникальные закупки (по номеру)
                for purchase in purchases:
                    purchase_number = purchase.get('Номер')
                    if purchase_number and purchase_number not in seen_numbers:
                        all_purchases.append(purchase)
                        seen_numbers.add(purchase_number)
            except Exception as e:
                print(f"[zakupki.lenreg.ru] ОШИБКА при парсинге результатов для запроса '{query}': {e}")
                import traceback
                traceback.print_exc()
                continue
        
        if not all_purchases:
            return pd.DataFrame()
        
        df = pd.DataFrame(all_purchases)
        
        # Переупорядочиваем колонки, чтобы "Ссылка на документацию" была третьей
        if 'Ссылка на документацию' in df.columns:
            cols = list(df.columns)
            # Убираем "Ссылка на документацию" из списка
            cols = [c for c in cols if c != 'Ссылка на документацию']
            # Вставляем её на третью позицию (индекс 2)
            if len(cols) >= 2:
                cols.insert(2, 'Ссылка на документацию')
            else:
                cols.append('Ссылка на документацию')
            df = df[cols]
        
        return df
    
    def save_to_excel(self, df: pd.DataFrame, filename: str = None):
        """Сохраняет DataFrame в Excel файл с форматированием (перенос текста и автовысота)"""
        from openpyxl import load_workbook
        from openpyxl.styles import Alignment, Font, Border, Side
        
        if filename is None:
            timestamp = datetime.now().strftime('%d%m%y_%H%M')
            filename = f"Быстрые_закупки_{timestamp}.xlsx"
        
        # Сохраняем DataFrame в Excel
        df.to_excel(filename, index=False, engine='openpyxl')
        
        # Открываем файл для форматирования
        wb = load_workbook(filename)
        ws = wb.active
        
        # Находим индекс колонки со ссылками
        link_col_idx = None
        for idx, col_name in enumerate(df.columns, start=1):
            if 'Ссылка' in col_name or 'ссылка' in col_name.lower():
                link_col_idx = idx
                break
        
        # Определяем стиль границы (толщина 1)
        thin_border = Border(
            left=Side(style='thin'),
            right=Side(style='thin'),
            top=Side(style='thin'),
            bottom=Side(style='thin')
        )
        
        # Находим индекс колонки с номерами (первая колонка)
        number_col_idx = 1 if '№' in df.columns else None
        
        # Применяем форматирование ко всем ячейкам
        for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
            for cell in row:
                # Специальное форматирование для колонки с номерами
                if number_col_idx and cell.column == number_col_idx:
                    cell.alignment = Alignment(
                        wrap_text=False,
                        vertical='center',
                        horizontal='center'
                    )
                else:
                    # Включаем перенос текста для остальных колонок
                    cell.alignment = Alignment(
                        wrap_text=True,
                        vertical='top',
                        horizontal='left'
                    )
                
                # Применяем границы (сетку)
                cell.border = thin_border
                
                # Если это колонка со ссылками и ячейка содержит ссылку
                if link_col_idx and cell.column == link_col_idx and cell.row > 1:
                    if cell.value and isinstance(cell.value, str):
                        url = str(cell.value).strip()
                        # Проверяем, что это ссылка
                        if url and ('http' in url or url.startswith('/') or url.startswith('www')):
                            # Нормализуем URL
                            if url.startswith('/'):
                                url = f"{self.BASE_URL}{url}"
                            elif not url.startswith('http'):
                                if url.startswith('www'):
                                    url = f"https://{url}"
                                else:
                                    url = f"{self.BASE_URL}/{url}"
                            
                            # Создаем гиперссылку
                            cell.hyperlink = url
                            cell.font = Font(color="0000FF", underline="single")  # Синий цвет, подчеркивание
                            cell.value = url  # Оставляем URL как текст для видимости
        
        # Устанавливаем ширину колонок (опционально, для лучшей читаемости)
        for column in ws.columns:
            max_length = 0
            column_letter = column[0].column_letter
            for cell in column:
                try:
                    if cell.value:
                        # Учитываем длину текста с переносом
                        cell_length = len(str(cell.value))
                        if cell_length > max_length:
                            max_length = cell_length
                except:
                    pass
            # Устанавливаем ширину колонки (но не слишком широкую)
            # Для колонки с номерами делаем узкой
            if number_col_idx and column_letter == ws.cell(row=1, column=number_col_idx).column_letter:
                adjusted_width = 8  # Узкая колонка для номеров
            # Для колонки со ссылками делаем шире
            elif link_col_idx and column_letter == ws.cell(row=1, column=link_col_idx).column_letter:
                adjusted_width = min(max_length + 2, 80)  # Для ссылок максимум 80
            else:
                adjusted_width = min(max_length + 2, 50)  # Максимум 50 символов
            ws.column_dimensions[column_letter].width = adjusted_width
        
        # Устанавливаем принудительную высоту строк на 6 строк текста
        # В Excel высота измеряется в пунктах: ~15 пунктов на строку текста
        # Для 6 строк: 6 * 15 = 90 пунктов
        rows_height = 90  # Высота для 6 строк текста
        
        # Устанавливаем высоту для всех строк данных (начиная со 2-й строки)
        for row_idx in range(2, ws.max_row + 1):
            ws.row_dimensions[row_idx].height = rows_height
        
        # Устанавливаем высоту для заголовка
        ws.row_dimensions[1].height = 30
        
        # Сохраняем изменения
        wb.save(filename)
        print(f"Данные сохранены в файл: {filename}")
        return filename
    
    def save_to_csv(self, df: pd.DataFrame, filename: str = None):
        """Сохраняет DataFrame в CSV файл"""
        if filename is None:
            timestamp = datetime.now().strftime('%d%m%y_%H%M')
            filename = f"Быстрые_закупки_{timestamp}.csv"
        
        df.to_csv(filename, index=False, encoding='utf-8-sig')
        print(f"Данные сохранены в файл: {filename}")
        return filename


class EstoreParser:
    """Класс для парсинга закупок с сайта estore.gz-spb.ru"""
    
    def _load_config(self):
        """Загружает настройки из config.json"""
        config_path = os.path.join(os.path.dirname(__file__), 'config.json')
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                all_config = json.load(f)
                site_config = all_config.get('estore_gz_spb', {})
                # Добавляем общее ключевое слово из корня конфига (может быть строкой или списком)
                site_config['default_query_text'] = all_config.get('default_query_text', 'проектирование')
                return site_config
        except FileNotFoundError:
            print(f"Файл настроек {config_path} не найден, используются значения по умолчанию")
            return {'default_query_text': 'проектирование'}
        except json.JSONDecodeError as e:
            print(f"Ошибка при чтении config.json: {e}, используются значения по умолчанию")
            return {'default_query_text': 'проектирование'}
    
    def __init__(self):
        # Загружаем настройки из config.json
        self.config = self._load_config()
        self.BASE_URL = self.config.get('base_url', 'https://estore.gz-spb.ru')
        self.SEARCH_URL = self.config.get('search_url', '/electronicshop/catalog/procedure/index/')
        self.default_params = self.config.get('default_params', {})
        # Поддерживаем как строку, так и список ключевых слов
        default_query = self.config.get('default_query_text', 'проектирование')
        if isinstance(default_query, list):
            self.default_query_text = default_query
        else:
            self.default_query_text = [default_query] if default_query else ['проектирование']
        
        # Минимальная сумма закупки для фильтрации (по умолчанию "0" - без фильтра)
        self.sum_from = self.config.get('sum_from', '0')
        
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        })
        # Отключаем предупреждения о небезопасных SSL запросах
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        
        # Загружаем настройки LLM фильтра
        self._load_llm_config()
        
        # Кэш для результатов LLM проверки (ключ - описание, значение - результат)
        self.llm_cache = {}
        self.llm_cache_hits = 0  # Счетчик попаданий в кэш
        self.llm_cache_misses = 0  # Счетчик промахов кэша
    
    def _load_llm_config(self):
        """Загружает настройки LLM фильтра из config.json"""
        config_path = os.path.join(os.path.dirname(__file__), 'config.json')
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                all_config = json.load(f)
                llm_config = all_config.get('llm_filter', {})
                OpenAI = _get_openai_client()
                self.llm_enabled = llm_config.get('enabled', False) and OpenAI is not None
                if self.llm_enabled:
                    self.llm_client = OpenAI(
                        api_key=llm_config.get('api_key', ''),
                        base_url=llm_config.get('base_url', 'https://foundation-models.api.cloud.ru/v1')
                    )
                    self.llm_model = llm_config.get('model', 'openai/gpt-oss-120b')
                    self.llm_max_tokens = llm_config.get('max_tokens', 10)
                    self.llm_temperature = llm_config.get('temperature', 0.1)
                    self.llm_timeout = llm_config.get('timeout', 120)  # Таймаут по умолчанию 120 секунд
                    self.llm_max_retries = llm_config.get('max_retries', 2)  # Количество попыток
                    self.llm_retry_delay = llm_config.get('retry_delay', 2)  # Задержка между попытками в секундах
                else:
                    self.llm_client = None
        except Exception as e:
            print(f"Ошибка при загрузке настроек LLM: {e}")
            self.llm_enabled = False
            self.llm_client = None
    
    def check_description_with_llm(self, description: str) -> bool:
        """
        Проверяет описание закупки через LLM на наличие требования разработки проектной документации.
        Возвращает True, если требование есть, False - если нет.
        Использует кэш для избежания повторных запросов к LLM для одинаковых описаний.
        """
        if not self.llm_enabled or not self.llm_client or not description:
            # Если LLM фильтр отключен или описание пустое, пропускаем проверку
            return True
        
        # Нормализуем описание для кэша (обрезаем до 2000 символов и убираем лишние пробелы)
        description_normalized = description[:2000].strip()
        
        # Проверяем кэш
        if hasattr(self, 'llm_cache') and description_normalized in self.llm_cache:
            cached_result = self.llm_cache[description_normalized]
            if hasattr(self, 'llm_cache_hits'):
                self.llm_cache_hits += 1
            print(f"[LLM] Использован кэш для описания (результат: {'да' if cached_result else 'нет'})")
            return cached_result
        
        # Увеличиваем счетчик промахов кэша
        if hasattr(self, 'llm_cache_misses'):
            self.llm_cache_misses += 1
        
        # Формируем запрос к LLM
        prompt = f"""Проанализируй следующее описание закупки и ответь одним словом: "да" или "нет".

Содержит ли описание требование разработки проектной документации (проектирования, проектных работ, проектной документации)?

Описание закупки:
{description_normalized}

Ответ (только "да" или "нет"):"""

        # Пытаемся выполнить запрос с повторными попытками
        for attempt in range(self.llm_max_retries + 1):
            try:
                if attempt > 0:
                    print(f"[LLM] Попытка {attempt + 1} из {self.llm_max_retries + 1}...")
                    time.sleep(self.llm_retry_delay)
                
                print(f"[LLM] Отправка запроса к LLM (таймаут: {self.llm_timeout}с)...")
                response = self.llm_client.chat.completions.create(
                    model=self.llm_model,
                    max_tokens=self.llm_max_tokens,
                    temperature=self.llm_temperature,
                    timeout=float(self.llm_timeout),  # Используем таймаут из конфига
                    messages=[
                        {
                            "role": "user",
                            "content": prompt
                        }
                    ]
                )
                
                # Проверяем, что ответ не пустой
                if not response or not response.choices or len(response.choices) == 0:
                    print("[LLM] Пустой ответ от LLM, пропускаем фильтр")
                    if hasattr(self, 'llm_cache'):
                        self.llm_cache[description_normalized] = True
                    return True
                
                content = response.choices[0].message.content
                if content is None:
                    print("[LLM] Ответ от LLM равен None, пропускаем фильтр")
                    if hasattr(self, 'llm_cache'):
                        self.llm_cache[description_normalized] = True
                    return True
                
                answer = content.strip().lower()
                print(f"[LLM] Получен ответ: {answer}")
                
                # Проверяем ответ
                result = 'да' in answer or 'yes' in answer
                
                # Сохраняем результат в кэш
                if hasattr(self, 'llm_cache'):
                    self.llm_cache[description_normalized] = result
                
                return result
                    
            except KeyboardInterrupt:
                # При прерывании пользователем (Ctrl+C) пробрасываем исключение выше
                print("\n[LLM] Запрос к LLM прерван пользователем")
                raise
            except Exception as e:
                error_msg = str(e)
                print(f"[LLM] Ошибка при попытке {attempt + 1}: {error_msg}")
                
                # Если это последняя попытка, пропускаем фильтр и сохраняем в кэш как True
                if attempt >= self.llm_max_retries:
                    print(f"[LLM] Все попытки исчерпаны, пропускаем фильтр для этой закупки")
                    if hasattr(self, 'llm_cache'):
                        self.llm_cache[description_normalized] = True
                    return True
                # Иначе продолжаем попытки
                continue
        
        # Если дошли сюда, значит все попытки не удались, сохраняем в кэш как True
        if hasattr(self, 'llm_cache'):
            self.llm_cache[description_normalized] = True
        return True
    
    def fetch_page(self, url: str) -> BeautifulSoup:
        """Получает HTML страницу и возвращает BeautifulSoup объект"""
        try:
            # Отключаем проверку SSL для estore.gz-spb.ru
            response = self.session.get(url, timeout=30, verify=False)
            response.raise_for_status()
            response.encoding = 'utf-8'
            return BeautifulSoup(response.text, 'lxml')
        except requests.RequestException as e:
            print(f"Ошибка при запросе к {url}: {e}")
            raise
    
    def parse_purchase_item(self, item_element) -> Dict:
        """Парсит один элемент закупки из HTML (строка таблицы или элемент списка)"""
        purchase_data = {}
        
        try:
            # Если это строка таблицы (tr), парсим ячейки по классам
            if item_element.name == 'tr':
                # Ищем ячейки по классам (структура estore.gz-spb.ru)
                name_cell = item_element.find('td', class_='row-name')
                if name_cell:
                    # Название и ссылка
                    link_elem = name_cell.find('a', href=True)
                    if link_elem:
                        link = link_elem.get('href')
                        if link.startswith('/'):
                            link = f"{self.BASE_URL}{link}"
                        elif not link.startswith('http'):
                            link = f"{self.BASE_URL}/{link}"
                        purchase_data['Ссылка на документацию'] = link
                        purchase_data['Описание'] = link_elem.get_text(strip=True)
                
                # Реестровый номер
                reestr_cell = item_element.find('td', class_='row-reestr_number')
                if reestr_cell:
                    purchase_data['Номер'] = reestr_cell.get_text(strip=True)
                
                # Заказчик
                customer_cell = item_element.find('td', class_='row-customer')
                if customer_cell:
                    purchase_data['Заказчик'] = customer_cell.get_text(strip=True)
                
                # Дата публикации
                pub_date_cell = item_element.find('td', class_='row-publication_date_time')
                if pub_date_cell:
                    pub_date = pub_date_cell.get_text(strip=True)
                    # Извлекаем дату в формате DD.MM.YYYY
                    date_match = re.search(r'(\d{1,2}\.\d{1,2}\.\d{4})', pub_date)
                    if date_match:
                        purchase_data['Дата публикации'] = date_match.group(1)
                
                # Срок окончания подачи оферт
                offer_end_cell = item_element.find('td', class_='row-offer_date_end')
                if offer_end_cell:
                    offer_end = offer_end_cell.get_text(strip=True)
                    date_match = re.search(r'(\d{1,2}\.\d{1,2}\.\d{4})', offer_end)
                    if date_match:
                        purchase_data['Срок окончания подачи оферт'] = date_match.group(1)
                
                # Стоимость
                sum_cell = item_element.find('td', class_='row-max_sum')
                if sum_cell:
                    sum_text = sum_cell.get_text(strip=True)
                    # Убираем пробелы и добавляем "руб."
                    sum_clean = sum_text.replace(' ', '')
                    purchase_data['Стоимость'] = sum_clean + ' руб.'
                
                # Статус
                status_cell = item_element.find('td', class_='row-status')
                if status_cell:
                    purchase_data['Статус'] = status_cell.get_text(strip=True)
            else:
                # Для других элементов (div, li и т.д.) - старая логика
                cells = item_element.find_all('td')
                if len(cells) >= 2:
                    # Извлекаем данные из ячеек
                    for i, cell in enumerate(cells):
                        cell_text = cell.get_text(strip=True)
                        
                        if not cell_text:
                            continue
                        
                        link_elem = cell.find('a', href=True)
                        if link_elem:
                            link = link_elem.get('href')
                            if link.startswith('/'):
                                link = f"{self.BASE_URL}{link}"
                            elif not link.startswith('http'):
                                link = f"{self.BASE_URL}/{link}"
                            purchase_data['Ссылка на документацию'] = link
                            
                            link_text = link_elem.get_text(strip=True)
                            if len(link_text) > 10:
                                purchase_data['Описание'] = link_text
                        
                        if i == 0 and not purchase_data.get('Номер'):
                            number_match = re.search(r'№\s*(\d+[-\d]*\d*)', cell_text)
                            if number_match:
                                purchase_data['Номер'] = number_match.group(1)
                            elif cell_text and len(cell_text) < 50:
                                purchase_data['Номер'] = cell_text
                        
                        if i == 1 and not purchase_data.get('Описание'):
                            if len(cell_text) > 10:
                                purchase_data['Описание'] = cell_text
                        
                        if 'руб' in cell_text.lower():
                            cost_match = re.search(r'([\d\s,]+\.?\d*)\s*руб', cell_text)
                            if cost_match:
                                purchase_data['Стоимость'] = cost_match.group(1).strip() + ' руб.'
                        
                        date_match = re.search(r'(\d{1,2}\.\d{1,2}\.\d{4})', cell_text)
                        if date_match:
                            if not purchase_data.get('Срок окончания подачи оферт'):
                                purchase_data['Срок окончания подачи оферт'] = date_match.group(1)
                            elif not purchase_data.get('Срок'):
                                purchase_data['Срок'] = date_match.group(1)

                else:
                    # Для других элементов (div, li и т.д.), не таблица
                    # Ищем номер закупки
                    number_elem = item_element.find(['a', 'div', 'span'], class_=lambda x: x and ('number' in str(x).lower() or 'id' in str(x).lower()))
                    if not number_elem:
                        text = item_element.get_text()
                        number_match = re.search(r'№\s*(\d+)', text)
                        if number_match:
                            purchase_data['Номер'] = number_match.group(1)
                    else:
                        purchase_data['Номер'] = number_elem.get_text(strip=True)
                    
                    # Ищем описание/название
                    title_elem = item_element.find(['a', 'h3', 'h4', 'div'], class_=lambda x: x and ('title' in str(x).lower() or 'name' in str(x).lower()))
                    if title_elem:
                        purchase_data['Описание'] = title_elem.get_text(strip=True)
                    else:
                        text = item_element.get_text(separator=' ', strip=True)
                        if len(text) > 20:
                            purchase_data['Описание'] = text[:500]
                    
                    # Ищем ссылку на страницу закупки
                    link_elem = item_element.find('a', href=True)
                    if link_elem:
                        link = link_elem.get('href')
                        if link.startswith('/'):
                            link = f"{self.BASE_URL}{link}"
                        elif not link.startswith('http'):
                            link = f"{self.BASE_URL}/{link}"
                        purchase_data['Ссылка на документацию'] = link
                    
                    # Ищем стоимость
                    cost_elem = item_element.find(string=re.compile(r'[\d\s,]+\.?\d*\s*руб'))
                    if cost_elem:
                        cost_match = re.search(r'([\d\s,]+\.?\d*)\s*руб', cost_elem)
                        if cost_match:
                            purchase_data['Стоимость'] = cost_match.group(1).strip() + ' руб.'
                    
                    # Ищем даты
                    text = item_element.get_text(separator='\n', strip=True)
                    lines = [line.strip() for line in text.split('\n') if line.strip()]
                    
                    for line in lines:
                        if any(keyword in line for keyword in ['окончания подачи', 'срок подачи', 'прием заявок']):
                            date_match = re.search(r'(\d{1,2}\.\d{1,2}\.\d{4}|\d{1,2}\s+\w+\s+\d{4})', line)
                            if date_match:
                                purchase_data['Срок окончания подачи оферт'] = date_match.group(1)
                        
                        if any(keyword in line for keyword in ['Срок выполнения', 'выполнения работ', 'оказания услуг']):
                            date_match = re.search(r'(\d{1,2}\.\d{1,2}\.\d{4}|\d{1,2}\s+\w+\s+\d{4})', line)
                            if date_match:
                                purchase_data['Срок'] = date_match.group(1)
                        
                        if any(keyword in line for keyword in ['Заказчик', 'Организатор']):
                            parts = line.split(':')
                            if len(parts) > 1:
                                purchase_data['Заказчик'] = parts[-1].strip()
            
        except Exception as e:
            print(f"Ошибка при парсинге элемента закупки: {e}")
            import traceback
            traceback.print_exc()
        
        return purchase_data
    
    def parse_purchase_page(self, purchase_url: str) -> Dict:
        """Парсит страницу отдельной закупки для извлечения срока выполнения работ и срока исполнения контракта"""
        page_data = {}  # Инициализируем до try, чтобы избежать UnboundLocalError при ошибке
        try:
            soup = self.fetch_page(purchase_url)
            
            # Ищем срок выполнения работ и срок исполнения контракта на странице
            text = soup.get_text(separator='\n', strip=True)
            lines = [line.strip() for line in text.split('\n') if line.strip()]
            
            date_patterns = [
                r'(\d{1,2}\.\d{1,2}\.\d{4})',
                r'(\d{1,2}\s+\w+\s+\d{4}\s+г\.)',
                r'(\d{1,2}\s+\w+\s+\d{4})',
            ]
            
            # Ключевые слова для срока выполнения работ
            work_keywords = ['Срок выполнения', 'выполнения работ', 'оказания услуг', 'поставки товаров']
            # Ключевые слова для срока исполнения контракта
            contract_keywords = ['Срок исполнения контракта', 'Срок исполнения', 'Исполнение контракта', 'Срок действия контракта', 'исполнения контракта', 'действия контракта']
            
            for i, line in enumerate(lines):
                # Поиск срока выполнения работ
                if any(keyword in line for keyword in work_keywords):
                    for pattern in date_patterns:
                        date_match = re.search(pattern, line)
                        if date_match:
                            page_data['Срок'] = date_match.group(1)
                            break
                    
                    if 'Срок' not in page_data:
                        # Проверяем следующие строки
                        for j in range(i + 1, min(i + 5, len(lines))):
                            for pattern in date_patterns:
                                date_match = re.search(pattern, lines[j])
                                if date_match:
                                    page_data['Срок'] = date_match.group(1)
                                    break
                            if 'Срок' in page_data:
                                break
                
                # Поиск срока исполнения контракта
                if any(keyword in line for keyword in contract_keywords):
                    for pattern in date_patterns:
                        date_match = re.search(pattern, line)
                        if date_match:
                            page_data['Срок исполнения контракта'] = date_match.group(1)
                            break
                    
                    if 'Срок исполнения контракта' not in page_data:
                        # Проверяем следующие строки
                        for j in range(i + 1, min(i + 5, len(lines))):
                            for pattern in date_patterns:
                                date_match = re.search(pattern, lines[j])
                                if date_match:
                                    page_data['Срок исполнения контракта'] = date_match.group(1)
                                    break
                            if 'Срок исполнения контракта' in page_data:
                                break
                    
                    # Если нашли ключевое слово, но не нашли дату, берем текст после двоеточия
                    if 'Срок исполнения контракта' not in page_data and ':' in line:
                        parts = line.split(':')
                        if len(parts) > 1:
                            page_data['Срок исполнения контракта'] = parts[-1].strip()
            
            # Поиск контактной информации
            contact_info_parts = []
            
            # Паттерны для поиска
            phone_pattern = r'(\+?[78]?\s?\(?\d{3,4}\)?\s?\d{2,3}[\s\-]?\d{2}[\s\-]?\d{2}[\s\-]?\d{0,2})'
            email_pattern = r'([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})'
            
            # Ключевые слова для поиска контактного лица
            contact_keywords = [
                'Контактное лицо', 'Ответственное лицо', 'Контакт', 
                'ФИО', 'Фамилия', 'Имя', 'Отчество', 'Ответственный',
                'Специалист', 'Менеджер', 'Координатор'
            ]
            
            # Поиск в таблицах
            for table in soup.find_all('table'):
                rows = table.find_all('tr')
                for row in rows:
                    row_text = row.get_text(strip=True)
                    cells = row.find_all(['td', 'th'])
                    
                    for i, cell in enumerate(cells):
                        cell_text = cell.get_text(strip=True)
                        
                        # Ищем контактное лицо
                        for keyword in contact_keywords:
                            if keyword.lower() in cell_text.lower():
                                # Значение может быть в следующей ячейке или в той же
                                if i + 1 < len(cells):
                                    value_cell = cells[i + 1]
                                    value_text = value_cell.get_text(strip=True)
                                    if value_text and len(value_text) > 2 and len(value_text) < 100:
                                        contact_info_parts.append(f"Контакт: {value_text}")
                                        break
                                # Или в той же ячейке после ключевого слова
                                parts = cell_text.split(keyword, 1)
                                if len(parts) > 1:
                                    after_text = parts[1].strip().split('\n')[0].strip()
                                    if after_text and len(after_text) > 2 and len(after_text) < 100:
                                        contact_info_parts.append(f"Контакт: {after_text}")
                                        break
                        
                        # Ищем телефон
                        phone_match = re.search(phone_pattern, cell_text)
                        if phone_match:
                            phone = phone_match.group(1).strip()
                            if phone not in [p.split(': ')[1] if ': ' in p else '' for p in contact_info_parts]:
                                contact_info_parts.append(f"Тел: {phone}")
                        
                        # Ищем email
                        email_match = re.search(email_pattern, cell_text)
                        if email_match:
                            email = email_match.group(1).strip()
                            if email not in [e.split(': ')[1] if ': ' in e else '' for e in contact_info_parts]:
                                contact_info_parts.append(f"Email: {email}")
            
            # Поиск в тексте страницы
            for i, line in enumerate(lines):
                # Ищем контактное лицо
                for keyword in contact_keywords:
                    if keyword.lower() in line.lower():
                        # Извлекаем текст после ключевого слова
                        parts = re.split(keyword, line, flags=re.IGNORECASE)
                        if len(parts) > 1:
                            after_text = parts[1].strip()
                            # Убираем двоеточие и лишние символы
                            after_text = re.sub(r'^[:\s\-]+', '', after_text)
                            # Берем до первого переноса строки или до следующего ключевого слова
                            after_text = after_text.split('\n')[0].split(',')[0].strip()
                            if after_text and len(after_text) > 2 and len(after_text) < 100:
                                if not any(f"Контакт: {after_text}" in p for p in contact_info_parts):
                                    contact_info_parts.append(f"Контакт: {after_text}")
                        # Также проверяем следующую строку
                        if i + 1 < len(lines):
                            next_line = lines[i + 1].strip()
                            if next_line and len(next_line) > 2 and len(next_line) < 100 and not any(char.isdigit() for char in next_line[:3]):
                                if not any(f"Контакт: {next_line}" in p for p in contact_info_parts):
                                    contact_info_parts.append(f"Контакт: {next_line}")
                        break
                
                # Ищем телефон
                phone_match = re.search(phone_pattern, line)
                if phone_match:
                    phone = phone_match.group(1).strip()
                    if not any(f"Тел: {phone}" in p for p in contact_info_parts):
                        contact_info_parts.append(f"Тел: {phone}")
                
                # Ищем email
                email_match = re.search(email_pattern, line)
                if email_match:
                    email = email_match.group(1).strip()
                    if not any(f"Email: {email}" in p for p in contact_info_parts):
                        contact_info_parts.append(f"Email: {email}")
            
            # Объединяем всю контактную информацию
            if contact_info_parts:
                page_data['Информация о контактном лице'] = '; '.join(contact_info_parts)
            
        except Exception as e:
            print(f"Ошибка при парсинге страницы закупки {purchase_url}: {e}")
        
        return page_data
    
    def search_purchases(self, query_text = None, date_from: str = None) -> pd.DataFrame:
        """Выполняет поиск закупок и возвращает DataFrame"""
        # Используем значение из конфига, если query_text не указан
        if query_text is None:
            query_text = self.default_query_text
        
        # Поддерживаем как строку, так и список ключевых слов
        if isinstance(query_text, str):
            query_list = [query_text]
        elif isinstance(query_text, list):
            query_list = query_text
        else:
            query_list = ['проектирование']
        
        # Форматируем дату для URL (DD.MM.YYYY)
        if date_from:
            try:
                # Преобразуем из MM/DD/YYYY в DD.MM.YYYY
                if '/' in date_from:
                    parts = date_from.split()[0].split('/')
                    if len(parts) == 3:
                        date_from_formatted = f"{parts[1]}.{parts[0]}.{parts[2]}"
                    else:
                        date_from_formatted = datetime.now().strftime('%d.%m.%Y')
                else:
                    date_from_formatted = datetime.now().strftime('%d.%m.%Y')
            except:
                date_from_formatted = datetime.now().strftime('%d.%m.%Y')
        else:
            date_from_formatted = datetime.now().strftime('%d.%m.%Y')
        
        url = f"{self.BASE_URL}{self.SEARCH_URL}"
        
        # Выполняем поиск для каждого ключевого слова и объединяем результаты
        all_purchases = []
        seen_numbers = set()  # Для исключения дубликатов по номеру закупки
        
        for query in query_list:
            params = {
                'keywords': query,
                'offer_date_end-from': date_from_formatted,
                'fullSearch': '0'
            }
            
            purchases = []
            page = 1
            max_pages = 10
            
            while page <= max_pages:
                params['page'] = page
                
                try:
                    # Отключаем проверку SSL для estore.gz-spb.ru
                    response = self.session.get(url, params=params, timeout=30, verify=False)
                    response.raise_for_status()
                    response.encoding = 'utf-8'
                    soup = BeautifulSoup(response.text, 'lxml')
                    
                    # Сохраняем HTML для анализа на первой странице первого запроса
                    if page == 1 and query == query_list[0]:
                        with open('debug_estore_page.html', 'w', encoding='utf-8') as f:
                            f.write(soup.prettify())
                        print("HTML страницы estore.gz-spb.ru сохранен в debug_estore_page.html для анализа")
                except requests.RequestException as e:
                    print(f"Ошибка при запросе страницы {page} для запроса '{query}': {e}")
                    break
                
                # Ищем элементы закупок в таблице
                purchase_items = []
                
                # Ищем таблицу с классом mte-grid-table
                table = soup.find('table', class_='mte-grid-table')
                if table:
                    # Ищем tbody с данными
                    tbody = table.find('tbody')
                    if tbody:
                        # Берем все строки из tbody (это данные, не заголовки)
                        rows = tbody.find_all('tr')
                        for row in rows:
                            # Проверяем, что это строка с данными (имеет id вида rowId-число)
                            if row.get('id') and 'rowId-' in row.get('id', ''):
                                purchase_items.append(row)
                    else:
                        # Если нет tbody, берем все tr, кроме заголовков
                        rows = table.find_all('tr')
                        for row in rows:
                            if row.find('th'):
                                continue  # Пропускаем заголовки
                            if row.find_all('td'):
                                purchase_items.append(row)
                else:
                    # Если не нашли таблицу, ищем другие структуры
                    tables = soup.find_all('table')
                    for table in tables:
                        tbody = table.find('tbody')
                        if tbody:
                            rows = tbody.find_all('tr')
                            for row in rows:
                                if row.find('th'):
                                    continue
                                cells = row.find_all('td')
                                if len(cells) >= 2:
                                    purchase_items.append(row)
                
                # Стратегия 2: Ищем по классам (исключая заголовки)
                if not purchase_items:
                    all_items = soup.find_all(['div', 'tr', 'li'], class_=lambda x: x and (
                        'item' in str(x).lower() or 
                        'procedure' in str(x).lower() or
                        'lot' in str(x).lower() or
                        'purchase' in str(x).lower() or
                        'row' in str(x).lower()
                    ))
                    for item in all_items:
                        # Пропускаем заголовки
                        item_text = item.get_text(strip=True).lower()
                        if any(keyword in item_text for keyword in ['наименование', 'номер', 'дата', 'заказчик', 'стоимость']) and len(item_text) < 100:
                            continue
                        purchase_items.append(item)
                
                # Стратегия 3: Ищем по структуре (ссылки на закупки)
                if not purchase_items:
                    links = soup.find_all('a', href=re.compile(r'/procedure|/lot|/purchase|/catalog'))
                    for link in links:
                        # Пропускаем ссылки в заголовках
                        parent = link.find_parent(['div', 'tr', 'li', 'td'])
                        if parent:
                            parent_text = parent.get_text(strip=True).lower()
                            if any(keyword in parent_text for keyword in ['наименование', 'номер', 'дата']) and len(parent_text) < 50:
                                continue
                            if parent not in purchase_items:
                                purchase_items.append(parent)
                
                if not purchase_items:
                    break
                
                page_purchases = []
                
                for item in purchase_items:
                    purchase_data = self.parse_purchase_item(item)
                    if purchase_data and purchase_data.get('Номер'):
                        # Пропускаем итоговые строки, которые начинаются с "Всего:"
                        number = purchase_data.get('Номер', '').strip()
                        if number.startswith('Всего:'):
                            continue
                        
                        # Проверяем статус закупки - включаем только "Подача оферт" (не "Подача оферт завершена")
                        status = purchase_data.get('Статус', '').strip()
                        if status:
                            # Проверяем, что статус содержит "Подача оферт", но не "завершена" или "завершен"
                            if 'Подача оферт' in status:
                                # Исключаем статусы, где подача оферт завершена
                                if any(word in status.lower() for word in ['завершена', 'завершен', 'завершено']):
                                    continue
                            else:
                                # Если статус не содержит "Подача оферт", пропускаем
                                continue
                        
                        # Добавляем только уникальные закупки (по номеру)
                        purchase_number = purchase_data.get('Номер')
                        if purchase_number and purchase_number not in seen_numbers:
                            # Парсим страницу закупки для получения срока выполнения и срока исполнения контракта
                            if purchase_data.get('Ссылка на документацию'):
                                purchase_url = purchase_data['Ссылка на документацию']  # Сохраняем ссылку на страницу закупки
                                page_data = self.parse_purchase_page(purchase_url)
                                if 'Срок' in page_data:
                                    purchase_data['Срок'] = page_data['Срок']
                                if 'Срок исполнения контракта' in page_data:
                                    purchase_data['Срок исполнения контракта'] = page_data['Срок исполнения контракта']
                                if 'Информация о контактном лице' in page_data:
                                    purchase_data['Информация о контактном лице'] = page_data['Информация о контактном лице']
                                time.sleep(0.5)
                            
                            # Фильтрация по описанию через LLM
                            description = purchase_data.get('Описание', '')
                            if description and not self.check_description_with_llm(description):
                                print(f"[estore.gz-spb.ru] Закупка {purchase_number} исключена: не содержит требования разработки проектной документации")
                                continue
                            
                            purchase_data['Дата парсинга'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                            purchase_data['Источник'] = 'estore.gz-spb.ru'
                            page_purchases.append(purchase_data)
                            all_purchases.append(purchase_data)
                            seen_numbers.add(purchase_number)
                
                if not page_purchases:
                    break
                
                # Проверяем наличие следующей страницы
                next_page = soup.find('a', string=re.compile(r'Следующая|Next|>'))
                if not next_page:
                    break
                
                page += 1
                time.sleep(1)
        
        if not all_purchases:
            return pd.DataFrame()
        
        # Выводим статистику использования кэша LLM
        if hasattr(self, 'llm_cache_hits') and hasattr(self, 'llm_cache_misses'):
            total_checks = self.llm_cache_hits + self.llm_cache_misses
            if total_checks > 0:
                cache_hit_rate = (self.llm_cache_hits / total_checks) * 100
                print(f"\n[LLM] Статистика кэша: попаданий {self.llm_cache_hits}, промахов {self.llm_cache_misses}, эффективность {cache_hit_rate:.1f}%")
        
        df = pd.DataFrame(all_purchases)
        return df
    
    def parse_purchase_page(self, purchase_url: str) -> Dict:
        """Парсит страницу отдельной закупки для извлечения полной информации"""
        page_data = {
            'Ссылка на документацию': purchase_url,
            'Дата парсинга': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        }
        
        try:
            soup = self.fetch_page(purchase_url)
            
            # Получаем весь текст страницы
            page_text = soup.get_text(separator='\n', strip=True)
            lines = [line.strip() for line in page_text.split('\n') if line.strip()]
            
            # Паттерны для дат
            date_patterns = [
                r'(\d{1,2}\.\d{1,2}\.\d{4})',
                r'(\d{1,2}\s+\w+\s+\d{4}\s+г\.)',
                r'(\d{4}-\d{2}-\d{2})',
            ]
            
            # Поиск номера закупки
            number_patterns = [
                r'№\s*(\d+[-\d]*\d*)',
                r'Номер[:\s]+(\d+[-\d]*\d*)',
                r'(\d+[-\d]*\d*)',
            ]
            
            for line in lines[:50]:  # Проверяем первые 50 строк
                for pattern in number_patterns:
                    match = re.search(pattern, line, re.IGNORECASE)
                    if match:
                        page_data['Номер'] = match.group(1)
                        break
                if 'Номер' in page_data:
                    break
            
            # Поиск описания (обычно в заголовке или первых строках)
            title = soup.find('title')
            if title:
                page_data['Описание'] = title.get_text(strip=True)[:500]
            
            h1 = soup.find('h1')
            if h1 and ('Описание' not in page_data or len(page_data.get('Описание', '')) < 20):
                h1_text = h1.get_text(strip=True)
                if len(h1_text) > 20:
                    page_data['Описание'] = h1_text[:500]
            
            # Ключевые слова для срока выполнения работ
            work_keywords = ['Срок выполнения', 'выполнения работ', 'оказания услуг', 'поставки товаров']
            # Ключевые слова для срока исполнения контракта
            contract_keywords = ['Срок исполнения контракта', 'Срок исполнения', 'Исполнение контракта', 'исполнения контракта']
            # Ключевые слова для срока окончания подачи оферт
            offer_keywords = ['окончания подачи', 'срок подачи', 'прием заявок', 'окончание подачи']
            
            for i, line in enumerate(lines):
                # Поиск срока выполнения работ
                if any(keyword in line for keyword in work_keywords):
                    for pattern in date_patterns:
                        date_match = re.search(pattern, line)
                        if date_match:
                            page_data['Срок'] = date_match.group(1)
                            break
                    
                    if 'Срок' not in page_data:
                        for j in range(i + 1, min(i + 5, len(lines))):
                            for pattern in date_patterns:
                                date_match = re.search(pattern, lines[j])
                                if date_match:
                                    page_data['Срок'] = date_match.group(1)
                                    break
                            if 'Срок' in page_data:
                                break
                
                # Поиск срока исполнения контракта
                if any(keyword in line for keyword in contract_keywords):
                    for pattern in date_patterns:
                        date_match = re.search(pattern, line)
                        if date_match:
                            page_data['Срок исполнения контракта'] = date_match.group(1)
                            break
                    
                    if 'Срок исполнения контракта' not in page_data:
                        for j in range(i + 1, min(i + 5, len(lines))):
                            for pattern in date_patterns:
                                date_match = re.search(pattern, lines[j])
                                if date_match:
                                    page_data['Срок исполнения контракта'] = date_match.group(1)
                                    break
                            if 'Срок исполнения контракта' in page_data:
                                break
                
                # Поиск срока окончания подачи оферт
                if any(keyword in line.lower() for keyword in offer_keywords):
                    for pattern in date_patterns:
                        date_match = re.search(pattern, line)
                        if date_match:
                            page_data['Срок окончания подачи оферт'] = date_match.group(1)
                            break
            
            # Поиск стоимости
            for line in lines:
                if 'руб' in line.lower() or 'стоимость' in line.lower():
                    cost_match = re.search(r'([\d\s,]+\.?\d*)\s*руб', line, re.IGNORECASE)
                    if cost_match:
                        page_data['Стоимость'] = cost_match.group(1).strip() + ' руб.'
                        break
            
            # Поиск заказчика
            for line in lines:
                if any(keyword in line.lower() for keyword in ['заказчик', 'организатор', 'покупатель']):
                    parts = line.split(':')
                    if len(parts) > 1:
                        page_data['Заказчик'] = parts[-1].strip()[:200]
                        break
            
            # Поиск контактной информации
            contact_info_parts = []
            
            phone_pattern = r'(\+?[78]?\s?\(?\d{3,4}\)?\s?\d{2,3}[\s\-]?\d{2}[\s\-]?\d{2}[\s\-]?\d{0,2})'
            email_pattern = r'([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})'
            
            contact_keywords = [
                'Контактное лицо', 'Ответственное лицо', 'Контакт', 
                'ФИО', 'Фамилия', 'Имя', 'Отчество', 'Ответственный',
                'Специалист', 'Менеджер', 'Координатор'
            ]
            
            # Поиск в таблицах
            for table in soup.find_all('table'):
                rows = table.find_all('tr')
                for row in rows:
                    row_text = row.get_text(strip=True)
                    cells = row.find_all(['td', 'th'])
                    
                    for i, cell in enumerate(cells):
                        cell_text = cell.get_text(strip=True)
                        
                        for keyword in contact_keywords:
                            if keyword.lower() in cell_text.lower():
                                if i + 1 < len(cells):
                                    value_cell = cells[i + 1]
                                    value_text = value_cell.get_text(strip=True)
                                    if value_text and len(value_text) > 2 and len(value_text) < 100:
                                        contact_info_parts.append(f"Контакт: {value_text}")
                                        break
                        
                        phone_match = re.search(phone_pattern, cell_text)
                        if phone_match:
                            phone = phone_match.group(1).strip()
                            if phone not in [p.split(': ')[1] if ': ' in p else '' for p in contact_info_parts]:
                                contact_info_parts.append(f"Тел: {phone}")
                        
                        email_match = re.search(email_pattern, cell_text)
                        if email_match:
                            email = email_match.group(1).strip()
                            if email not in [e.split(': ')[1] if ': ' in e else '' for e in contact_info_parts]:
                                contact_info_parts.append(f"Email: {email}")
            
            # Поиск в тексте страницы
            for i, line in enumerate(lines):
                for keyword in contact_keywords:
                    if keyword.lower() in line.lower():
                        parts = re.split(keyword, line, flags=re.IGNORECASE)
                        if len(parts) > 1:
                            after_text = parts[1].strip()
                            after_text = re.sub(r'^[:\s\-]+', '', after_text)
                            after_text = after_text.split('\n')[0].split(',')[0].strip()
                            if after_text and len(after_text) > 2 and len(after_text) < 100:
                                if not any(f"Контакт: {after_text}" in p for p in contact_info_parts):
                                    contact_info_parts.append(f"Контакт: {after_text}")
                        break
                
                phone_match = re.search(phone_pattern, line)
                if phone_match:
                    phone = phone_match.group(1).strip()
                    if not any(f"Тел: {phone}" in p for p in contact_info_parts):
                        contact_info_parts.append(f"Тел: {phone}")
                
                email_match = re.search(email_pattern, line)
                if email_match:
                    email = email_match.group(1).strip()
                    if not any(f"Email: {email}" in p for p in contact_info_parts):
                        contact_info_parts.append(f"Email: {email}")
            
            if contact_info_parts:
                page_data['Информация о контактном лице'] = '; '.join(contact_info_parts)
            
            # Статус
            status_keywords = ['активна', 'активная', 'срочная', 'прием заявок', 'подача оферт']
            for line in lines[:30]:
                for keyword in status_keywords:
                    if keyword in line.lower():
                        page_data['Статус'] = line[:100]
                        break
                if 'Статус' in page_data:
                    break
            
        except Exception as e:
            print(f"[estore.gz-spb.ru] Ошибка при парсинге страницы закупки {purchase_url}: {e}")
            import traceback
            traceback.print_exc()
        
        return page_data
    
    def parse_api_response(self, data) -> List[Dict]:
        """Парсит ответ API и извлекает данные о закупках"""
        purchases = []
        
        # Различные структуры ответа API
        if isinstance(data, list):
            purchases = data
        elif isinstance(data, dict):
            # Ищем данные в различных ключах
            possible_keys = ['data', 'items', 'results', 'purchases', 'list', 'content', 'records']
            for key in possible_keys:
                if key in data and isinstance(data[key], list):
                    purchases = data[key]
                    break
            
            # Если не нашли список, возможно данные в корне
            if not purchases and ('id' in data or 'number' in data):
                purchases = [data]
        
        return purchases
    
    def extract_purchase_links(self, data) -> List[str]:
        """Извлекает ссылки на страницы закупок из ответа API"""
        links = []
        purchases = self.parse_api_response(data)
        
        print(f"[estore.gz-spb.ru] Извлечение ссылок из {len(purchases)} закупок...")
        
        for purchase in purchases:
            if isinstance(purchase, dict):
                # Ищем ссылку в различных возможных полях (приоритет полей с URL)
                link_fields = ['url', 'link', 'href', 'pageUrl', 'detailUrl', 'purchaseUrl',
                              'viewUrl', 'fullUrl',
                              'id', 'number', 'purchaseId', 'purchaseNumber', 'planId']
                
                link_found = False
                for field in link_fields:
                    if field in purchase:
                        value = purchase[field]
                        if value is None:
                            continue
                            
                        # Преобразуем в строку, если это число
                        if isinstance(value, (int, float)):
                            value = str(value)
                        
                        if isinstance(value, str) and value.strip():
                            # Если это ID или номер, формируем ссылку
                            if field in ['id', 'number', 'purchaseId', 'purchaseNumber', 'planId']:
                                # Пробуем различные форматы ссылок
                                possible_urls = [
                                    f"{self.BASE_URL}/purchasePlan/{value}",
                                    f"{self.BASE_URL}/purchase/{value}",
                                    f"{self.BASE_URL}/purchasePlan/detail/{value}",
                                    f"{self.BASE_URL}/purchasePlan/view/{value}",
                                    f"{self.BASE_URL}/purchasePlanHome/{value}",
                                    f"{self.BASE_URL}/purchasePlan/detail?id={value}",
                                ]
                                links.extend(possible_urls)
                                link_found = True
                            elif value.startswith('http'):
                                links.append(value)
                                link_found = True
                            elif value.startswith('/'):
                                links.append(f"{self.BASE_URL}{value}")
                                link_found = True
                            elif '/' in value or '?' in value:
                                # Похоже на путь
                                if not value.startswith('http'):
                                    links.append(f"{self.BASE_URL}/{value.lstrip('/')}")
                                else:
                                    links.append(value)
                                link_found = True
                            
                            if link_found:
                                break
                
                # Если не нашли ссылку, но есть ID или номер, пробуем стандартные форматы
                if not link_found:
                    for id_field in ['id', 'number', 'purchaseId', 'planId']:
                        if id_field in purchase:
                            value = purchase[id_field]
                            if value:
                                if isinstance(value, (int, float)):
                                    value = str(value)
                                possible_urls = [
                                    f"{self.BASE_URL}/purchasePlan/{value}",
                                    f"{self.BASE_URL}/purchasePlan/detail/{value}",
                                ]
                                links.extend(possible_urls)
                                break
        
        # Убираем дубликаты
        unique_links = list(set(links))
        print(f"[estore.gz-spb.ru] Найдено уникальных ссылок: {len(unique_links)}")
        
        return unique_links
    
    def _try_api_request(self, endpoint: str, query: str, sum_from: str, page_num: int = 1) -> Optional[Dict]:
        """Пытается сделать запрос к API endpoint"""
        # Пробуем GET с параметрами (приоритетный метод для /api/purchasePlan/list)
        params = {
            'query': query,
            'sumFrom': sum_from,
            'page': page_num
        }
        
        try:
            response = self.session.get(endpoint, params=params, timeout=30, verify=False)
            if response.status_code == 200:
                try:
                    return {'type': 'json', 'data': response.json(), 'status': 200}
                except:
                    return {'type': 'html', 'data': BeautifulSoup(response.text, 'lxml'), 'status': 200}
        except Exception as e:
            print(f"[estore.gz-spb.ru] Ошибка GET запроса к {endpoint}: {e}")
        
        # Пробуем POST с JSON
        json_data_variants = [
            {'query': query, 'sumFrom': sum_from, 'page': page_num},
            {'name': query, 'sumFrom': sum_from, 'page': page_num},
            {'keywords': query, 'minSum': sum_from, 'page': page_num},
            {'search': query, 'sum_from': sum_from, 'page': page_num},
            {'text': query, 'sumFrom': sum_from, 'page': page_num, 'pageSize': 20},
        ]
        
        for json_data in json_data_variants:
            try:
                response = self.session.post(endpoint, json=json_data, timeout=15, verify=False, headers={
                    'Content-Type': 'application/json',
                    'Accept': 'application/json'
                })
                if response.status_code == 200:
                    try:
                        return {'type': 'json', 'data': response.json(), 'status': 200}
                    except:
                        return {'type': 'html', 'data': BeautifulSoup(response.text, 'lxml'), 'status': 200}
            except:
                continue
        
        # Пробуем POST с form-data
        form_data_variants = [
            {'query': query, 'sumFrom': sum_from, 'page': str(page_num)},
            {'name': query, 'sumFrom': sum_from, 'page': str(page_num)},
        ]
        
        for form_data in form_data_variants:
            try:
                response = self.session.post(endpoint, data=form_data, timeout=15, verify=False)
                if response.status_code == 200:
                    try:
                        return {'type': 'json', 'data': response.json(), 'status': 200}
                    except:
                        return {'type': 'html', 'data': BeautifulSoup(response.text, 'lxml'), 'status': 200}
            except:
                continue
        
        return None
    
    # УДАЛЕН: неправильный метод search_purchases, использующий API
    # Используется правильный метод search_purchases выше, который парсит HTML
    def _deleted_search_purchases_api(self, query_text = None, date_from: str = None) -> pd.DataFrame:
        """УДАЛЕН: Выполняет поиск закупок через API и возвращает DataFrame"""
        # Используем значение из конфига, если query_text не указан
        if query_text is None:
            query_text = self.default_query_text
        
        # Поддерживаем как строку, так и список ключевых слов
        if isinstance(query_text, str):
            query_list = [query_text]
        elif isinstance(query_text, list):
            query_list = query_text
        else:
            query_list = ['проектирование']
        
        # Выполняем поиск для каждого ключевого слова и объединяем результаты
        all_purchases = []
        seen_numbers = set()
        seen_urls = set()
        
        # Приоритетный API endpoint
        api_endpoint = f"{self.BASE_URL}/api/purchasePlan/list"
        
        # Обрабатываем каждый поисковый запрос
        for query in query_list:
            print(f"\n[estore.gz-spb.ru] Поиск для запроса: '{query}'")
            
            # Делаем запрос к API
            params = {
                'query': query,
                'sumFrom': self.sum_from,
                'page': 1
            }
            
            try:
                print(f"[estore.gz-spb.ru] Запрос к API: GET {api_endpoint}")
                print(f"[estore.gz-spb.ru] Параметры: {params}")
                
                response = self.session.get(api_endpoint, params=params, timeout=30, verify=False)
                print(f"[estore.gz-spb.ru] Статус ответа: {response.status_code}")
                
                if response.status_code == 200:
                    # Проверяем тип контента
                    content_type = response.headers.get('Content-Type', '').lower()
                    is_json = 'application/json' in content_type or 'text/json' in content_type
                    
                    # Проверяем, не пустой ли ответ
                    if not response.text or not response.text.strip():
                        print(f"[estore.gz-spb.ru] ✗ Получен пустой ответ от API")
                        continue
                    
                    try:
                        # Пробуем распарсить как JSON
                        api_data = response.json()
                        print(f"[estore.gz-spb.ru] ✓ Успешно получен JSON ответ")
                        
                        # Извлекаем ссылки на закупки из ответа API
                        purchase_links = self.extract_purchase_links(api_data)
                        
                        if not purchase_links:
                            print(f"[estore.gz-spb.ru] Ссылки на закупки не найдены в ответе API")
                            # Пробуем извлечь данные напрямую из JSON, если они там есть
                            purchases_from_api = self.parse_api_response(api_data)
                            if purchases_from_api:
                                print(f"[estore.gz-spb.ru] Найдено {len(purchases_from_api)} закупок в JSON ответе")
                                # Пробуем извлечь данные напрямую из JSON
                                for purchase_item in purchases_from_api:
                                    if isinstance(purchase_item, dict):
                                        purchase_data = {}
                                        
                                        # Извлекаем основные поля из JSON
                                        if 'id' in purchase_item:
                                            purchase_data['Номер'] = str(purchase_item['id'])
                                        elif 'number' in purchase_item:
                                            purchase_data['Номер'] = str(purchase_item['number'])
                                        
                                        if 'name' in purchase_item:
                                            purchase_data['Описание'] = purchase_item['name']
                                        elif 'title' in purchase_item:
                                            purchase_data['Описание'] = purchase_item['title']
                                        elif 'description' in purchase_item:
                                            purchase_data['Описание'] = purchase_item['description']
                                        
                                        if 'customer' in purchase_item:
                                            purchase_data['Заказчик'] = purchase_item['customer']
                                        elif 'organization' in purchase_item:
                                            purchase_data['Заказчик'] = purchase_item['organization']
                                        
                                        if 'amount' in purchase_item or 'sum' in purchase_item or 'price' in purchase_item:
                                            amount = purchase_item.get('amount') or purchase_item.get('sum') or purchase_item.get('price')
                                            if amount:
                                                purchase_data['Стоимость'] = f"{amount} руб."
                                        
                                        if 'endDate' in purchase_item:
                                            purchase_data['Срок окончания подачи оферт'] = purchase_item['endDate']
                                        elif 'deadline' in purchase_item:
                                            purchase_data['Срок окончания подачи оферт'] = purchase_item['deadline']
                                        
                                        if 'status' in purchase_item:
                                            purchase_data['Статус'] = purchase_item['status']
                                        
                                        # Ищем ссылку
                                        link = None
                                        for link_field in ['url', 'link', 'href', 'detailUrl', 'pageUrl']:
                                            if link_field in purchase_item:
                                                link = purchase_item[link_field]
                                                break
                                        
                                        if not link:
                                            # Формируем ссылку из ID
                                            purchase_id = purchase_item.get('id') or purchase_item.get('number') or purchase_item.get('planId')
                                            if purchase_id:
                                                # Пробуем различные форматы ссылок
                                                possible_links = [
                                                    f"{self.BASE_URL}/purchasePlan/detail/{purchase_id}",
                                                    f"{self.BASE_URL}/purchasePlan/{purchase_id}",
                                                    f"{self.BASE_URL}/purchasePlan/view/{purchase_id}",
                                                ]
                                                link = possible_links[0]  # Используем первый вариант
                                        
                                        if link:
                                            if link.startswith('/'):
                                                link = f"{self.BASE_URL}{link}"
                                            elif not link.startswith('http'):
                                                link = f"{self.BASE_URL}/{link}"
                                            purchase_data['Ссылка на документацию'] = link
                                        
                                        purchase_number = purchase_data.get('Номер')
                                        
                                        # Если номер не найден, используем ID из JSON
                                        if not purchase_number:
                                            purchase_id = purchase_item.get('id') or purchase_item.get('number') or purchase_item.get('planId')
                                            if purchase_id:
                                                purchase_number = str(purchase_id)
                                                purchase_data['Номер'] = purchase_number
                                        
                                        # Если все еще нет номера, но есть ссылка, используем ссылку как идентификатор
                                        if not purchase_number and link:
                                            # Извлекаем ID из ссылки
                                            url_parts = link.split('/')
                                            for part in reversed(url_parts):
                                                part = part.split('?')[0].split('#')[0]
                                                if part and (part.isdigit() or re.match(r'^\d+[-\d]*\d*$', part)):
                                                    purchase_number = part
                                                    purchase_data['Номер'] = purchase_number
                                                    break
                                        
                                        # Если номер все еще не найден, пропускаем эту закупку
                                        if not purchase_number:
                                            print(f"[estore.gz-spb.ru] Пропущена закупка: не удалось определить номер")
                                            continue
                                        
                                        if purchase_number not in seen_numbers:
                                            # Скачиваем и парсим страницу закупки для получения полной информации
                                            if link and link not in seen_urls:
                                                print(f"[estore.gz-spb.ru] Загрузка страницы закупки: {link}")
                                                try:
                                                    page_data = self.parse_purchase_page(link)
                                                    
                                                    # Объединяем данные из API и со страницы (приоритет данным со страницы)
                                                    for key, value in page_data.items():
                                                        if value:
                                                            purchase_data[key] = value
                                                    
                                                    seen_urls.add(link)
                                                    time.sleep(0.5)  # Задержка между запросами
                                                except Exception as e:
                                                    print(f"[estore.gz-spb.ru] Ошибка при парсинге страницы {link}: {e}")
                                                    # Продолжаем с данными из API
                                            
                                            # Проверка через LLM фильтр
                                            description = purchase_data.get('Описание', '')
                                            if description and not self.check_description_with_llm(description):
                                                print(f"[estore.gz-spb.ru] Закупка {purchase_number} исключена: не содержит требования разработки проектной документации")
                                                seen_numbers.add(purchase_number)
                                                continue
                                            
                                            purchase_data['Дата парсинга'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                                            purchase_data['Источник'] = 'estore.gz-spb.ru'
                                            
                                            # Убеждаемся, что есть ссылка
                                            if 'Ссылка на документацию' not in purchase_data and link:
                                                purchase_data['Ссылка на документацию'] = link
                                            
                                            all_purchases.append(purchase_data)
                                            seen_numbers.add(purchase_number)
                        
                        else:
                            # Парсим страницы закупок по найденным ссылкам
                            print(f"[estore.gz-spb.ru] Найдено {len(purchase_links)} ссылок на закупки")
                            
                            for i, link in enumerate(purchase_links, 1):
                                if link in seen_urls:
                                    continue
                                
                                print(f"[estore.gz-spb.ru] [{i}/{len(purchase_links)}] Обработка закупки: {link}")
                                
                                try:
                                    # Парсим страницу закупки
                                    purchase_data = self.parse_purchase_page(link)
                                    
                                    if purchase_data:
                                        purchase_number = purchase_data.get('Номер')
                                        
                                        # Если номер не найден, пробуем извлечь из URL
                                        if not purchase_number:
                                            # Извлекаем ID из URL
                                            url_parts = link.split('/')
                                            for part in reversed(url_parts):
                                                # Убираем параметры запроса
                                                part = part.split('?')[0].split('#')[0]
                                                if part and (part.isdigit() or re.match(r'^\d+[-\d]*\d*$', part)):
                                                    purchase_number = part
                                                    purchase_data['Номер'] = purchase_number
                                                    break
                                        
                                        # Если номер все еще не найден, используем URL как идентификатор
                                        if not purchase_number:
                                            purchase_number = link
                                        
                                        # Проверяем, не обрабатывали ли мы уже эту закупку
                                        if purchase_number not in seen_numbers and link not in seen_urls:
                                            # Проверка через LLM фильтр
                                            description = purchase_data.get('Описание', '')
                                            if description and not self.check_description_with_llm(description):
                                                print(f"[estore.gz-spb.ru] Закупка {purchase_number} исключена: не содержит требования разработки проектной документации")
                                                seen_urls.add(link)
                                                seen_numbers.add(purchase_number)
                                                continue
                                            
                                            purchase_data['Дата парсинга'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                                            purchase_data['Источник'] = 'estore.gz-spb.ru'
                                            
                                            # Убеждаемся, что есть ссылка
                                            if 'Ссылка на документацию' not in purchase_data:
                                                purchase_data['Ссылка на документацию'] = link
                                            
                                            all_purchases.append(purchase_data)
                                            seen_numbers.add(purchase_number)
                                            seen_urls.add(link)
                                        
                                    time.sleep(0.5)  # Задержка между запросами
                                    
                                except Exception as e:
                                    print(f"[estore.gz-spb.ru] Ошибка при обработке закупки {link}: {e}")
                                    seen_urls.add(link)
                                    continue
                    
                    except json.JSONDecodeError as e:
                        print(f"[estore.gz-spb.ru] ✗ Ошибка парсинга JSON ответа: {e}")
                        print(f"[estore.gz-spb.ru] Content-Type: {content_type}")
                        print(f"[estore.gz-spb.ru] Размер ответа: {len(response.text)} байт")
                        
                        # Пробуем определить, что это за ответ
                        response_preview = response.text[:200].strip()
                        if response_preview.startswith('<'):
                            print(f"[estore.gz-spb.ru] Похоже, получен HTML ответ вместо JSON")
                            print(f"[estore.gz-spb.ru] Возможно, API endpoint изменился или требуется другой метод запроса")
                        elif len(response.text) < 1000:
                            print(f"[estore.gz-spb.ru] Содержимое ответа: {response.text}")
                        else:
                            print(f"[estore.gz-spb.ru] Первые 500 символов ответа: {response.text[:500]}")
                        
                        # Если это HTML, пробуем парсить как HTML страницу
                        if response_preview.startswith('<'):
                            print(f"[estore.gz-spb.ru] Пробуем парсить как HTML страницу...")
                            try:
                                soup = BeautifulSoup(response.text, 'lxml')
                                
                                # Сначала извлекаем все ссылки на закупки из HTML
                                purchase_links_from_html = []
                                
                                # Ищем ссылки на страницы закупок по различным паттернам
                                link_patterns = [
                                    '/purchasePlan/',
                                    '/purchasePlan/detail/',
                                    '/purchasePlan/view/',
                                    '/purchasePlanHome/',
                                    '/purchase/',
                                    'purchasePlan',
                                    'purchase',
                                ]
                                
                                # Ищем все ссылки в HTML
                                all_links = soup.find_all('a', href=True)
                                print(f"[estore.gz-spb.ru] Найдено {len(all_links)} ссылок в HTML для анализа")
                                
                                for link_elem in all_links:
                                    href = link_elem.get('href', '')
                                    if not href:
                                        continue
                                    
                                    # Пропускаем служебные ссылки
                                    if any(skip in href.lower() for skip in ['javascript:', 'mailto:', '#', 'void(0)']):
                                        continue
                                    
                                    # Проверяем, похожа ли ссылка на ссылку на закупку
                                    is_purchase_link = False
                                    for pattern in link_patterns:
                                        if pattern.lower() in href.lower():
                                            is_purchase_link = True
                                            break
                                    
                                    # Также проверяем, содержит ли ссылка ID (цифры) и похожа на ссылку на детали
                                    if not is_purchase_link:
                                        # Проверяем, есть ли в ссылке цифры и она похожа на детальную страницу
                                        if re.search(r'/\d+', href) or re.search(r'id=\d+', href.lower()):
                                            # Проверяем, что это не просто номер страницы или другой параметр
                                            if any(keyword in href.lower() for keyword in ['detail', 'view', 'purchase', 'plan']):
                                                is_purchase_link = True
                                    
                                    if is_purchase_link:
                                        # Нормализуем ссылку
                                        if href.startswith('/'):
                                            full_link = f"{self.BASE_URL}{href}"
                                        elif href.startswith('http'):
                                            full_link = href
                                        else:
                                            full_link = f"{self.BASE_URL}/{href}"
                                        
                                        # Убираем параметры запроса и якоря для проверки уникальности
                                        clean_link = full_link.split('?')[0].split('#')[0]
                                        
                                        # Проверяем, что это действительно ссылка на закупку (содержит ID или номер)
                                        if clean_link not in purchase_links_from_html:
                                            purchase_links_from_html.append(clean_link)
                                
                                print(f"[estore.gz-spb.ru] Найдено {len(purchase_links_from_html)} ссылок на закупки в HTML")
                                if purchase_links_from_html and len(purchase_links_from_html) <= 10:
                                    print(f"[estore.gz-spb.ru] Найденные ссылки:")
                                    for idx, link in enumerate(purchase_links_from_html, 1):
                                        print(f"[estore.gz-spb.ru]   {idx}. {link}")
                                elif purchase_links_from_html:
                                    print(f"[estore.gz-spb.ru] Первые 5 ссылок:")
                                    for idx, link in enumerate(purchase_links_from_html[:5], 1):
                                        print(f"[estore.gz-spb.ru]   {idx}. {link}")
                                
                                # Если нашли ссылки, парсим страницы закупок
                                if purchase_links_from_html:
                                    for i, link in enumerate(purchase_links_from_html, 1):
                                        if link in seen_urls:
                                            continue
                                        
                                        print(f"[estore.gz-spb.ru] [{i}/{len(purchase_links_from_html)}] Обработка закупки: {link}")
                                        
                                        try:
                                            purchase_data = self.parse_purchase_page(link)
                                            
                                            if purchase_data:
                                                purchase_number = purchase_data.get('Номер')
                                                
                                                # Если номер не найден, пробуем извлечь из URL
                                                if not purchase_number:
                                                    url_parts = link.split('/')
                                                    for part in reversed(url_parts):
                                                        part = part.split('?')[0].split('#')[0]
                                                        if part and (part.isdigit() or re.match(r'^\d+[-\d]*\d*$', part)):
                                                            purchase_number = part
                                                            purchase_data['Номер'] = purchase_number
                                                            break
                                                
                                                if not purchase_number:
                                                    purchase_number = link
                                                
                                                if purchase_number not in seen_numbers and link not in seen_urls:
                                                    description = purchase_data.get('Описание', '')
                                                    if description and not self.check_description_with_llm(description):
                                                        print(f"[estore.gz-spb.ru] Закупка {purchase_number} исключена")
                                                        seen_urls.add(link)
                                                        seen_numbers.add(purchase_number)
                                                        continue
                                                    
                                                    purchase_data['Дата парсинга'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                                                    purchase_data['Источник'] = 'estore.gz-spb.ru'
                                                    
                                                    if 'Ссылка на документацию' not in purchase_data:
                                                        purchase_data['Ссылка на документацию'] = link
                                                    
                                                    all_purchases.append(purchase_data)
                                                    seen_numbers.add(purchase_number)
                                                    seen_urls.add(link)
                                            
                                            time.sleep(0.5)
                                            
                                        except Exception as e:
                                            print(f"[estore.gz-spb.ru] Ошибка при обработке закупки {link}: {e}")
                                            seen_urls.add(link)
                                            continue
                                
                                # Если ссылок не нашли, пробуем парсить таблицы (старый метод)
                                if not purchase_links_from_html:
                                    print(f"[estore.gz-spb.ru] Ссылки не найдены, пробуем парсить таблицы...")
                                    purchase_items = []
                                    tables = soup.find_all('table')
                                    for table in tables:
                                        tbody = table.find('tbody')
                                        if tbody:
                                            rows = tbody.find_all('tr')
                                            for row in rows:
                                                if row.find('th'):
                                                    continue
                                                cells = row.find_all('td')
                                                if len(cells) >= 2:
                                                    purchase_items.append(row)
                                    
                                    if purchase_items:
                                        print(f"[estore.gz-spb.ru] Найдено {len(purchase_items)} элементов в таблицах")
                                        for item in purchase_items:
                                            purchase_data = self.parse_purchase_item(item)
                                            if purchase_data and purchase_data.get('Номер'):
                                                purchase_number = purchase_data.get('Номер')
                                                if purchase_number and purchase_number not in seen_numbers:
                                                    if purchase_data.get('Ссылка на документацию'):
                                                        purchase_url = purchase_data['Ссылка на документацию']
                                                        page_data = self.parse_purchase_page(purchase_url)
                                                        for key, value in page_data.items():
                                                            if value:
                                                                purchase_data[key] = value
                                                        time.sleep(0.5)
                                                    
                                                    description = purchase_data.get('Описание', '')
                                                    if description and not self.check_description_with_llm(description):
                                                        print(f"[estore.gz-spb.ru] Закупка {purchase_number} исключена")
                                                        continue
                                                    
                                                    purchase_data['Дата парсинга'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                                                    purchase_data['Источник'] = 'estore.gz-spb.ru'
                                                    all_purchases.append(purchase_data)
                                                    seen_numbers.add(purchase_number)
                                    
                            except Exception as html_error:
                                print(f"[estore.gz-spb.ru] Ошибка при парсинге HTML: {html_error}")
                                import traceback
                                traceback.print_exc()
                        
                        # Пропускаем этот запрос, если не удалось обработать
                        continue
                
                else:
                    print(f"[estore.gz-spb.ru] ✗ Ошибка: статус {response.status_code}")
                    if response.status_code == 404:
                        print(f"[estore.gz-spb.ru] Endpoint не найден, возможно API изменился")
                    elif response.status_code == 403:
                        print(f"[estore.gz-spb.ru] Доступ запрещен, возможно требуется аутентификация")
                    elif response.status_code == 500:
                        print(f"[estore.gz-spb.ru] Внутренняя ошибка сервера")
                    else:
                        print(f"[estore.gz-spb.ru] Ответ сервера: {response.text[:200] if response.text else 'пустой'}")
            
            except requests.RequestException as e:
                print(f"[estore.gz-spb.ru] Ошибка при запросе к API: {e}")
                import traceback
                traceback.print_exc()
            except Exception as e:
                print(f"[estore.gz-spb.ru] Неожиданная ошибка: {e}")
                import traceback
                traceback.print_exc()
        
        if not all_purchases:
            print("[estore.gz-spb.ru] Не найдено закупок")
            return pd.DataFrame()
        
        print(f"[estore.gz-spb.ru] Всего найдено закупок: {len(all_purchases)}")
        
        # Создаем DataFrame
        df = pd.DataFrame(all_purchases)
        return df

