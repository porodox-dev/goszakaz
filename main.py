"""
Главный файл приложения для парсинга закупок
"""
import schedule
import time
from datetime import datetime
from parser import ZakupkiParser, EstoreParser
from telegram_sender import TelegramSender
import argparse
import sys
import json
import os


def run_parsing(query_text = None, output_format: str = "excel", date_from: str = None):
    """Выполняет парсинг закупок и сохраняет результаты"""
    # Если query_text не указан, используем значение из конфига парсеров
    if query_text is None:
        parser1 = ZakupkiParser()
        query_text = parser1.default_query_text
    
    # Поддерживаем как строку, так и список ключевых слов
    if isinstance(query_text, str):
        query_list = [query_text]
        query_display = query_text
    elif isinstance(query_text, list):
        query_list = query_text
        query_display = ', '.join(query_text)
    else:
        query_list = ['проектирование']
        query_display = 'проектирование'
    
    print(f"\n{'='*60}")
    print(f"Начало парсинга: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"Поисковые запросы: {query_display}")
    if date_from:
        print(f"Фильтр по дате от: {date_from}")
    else:
        print(f"Фильтр по дате: не установлен (будут показаны все закупки)")
    print(f"{'='*60}\n")
    
    parser1 = ZakupkiParser()
    parser2 = EstoreParser()
    
    try:
        all_dfs = []
        
        # Парсинг первого сайта
        print("\n--- Парсинг zakupki.lenreg.ru ---")
        try:
            df1 = parser1.search_purchases(
                query_text=query_list,
                page=1,
                take=20,
                urgent=False,
                only_proposal_requests=False,
                only_requests=False,
                only_archive=False,
                offer_submission_is_active=True,  # Ищем закупки с активной подачей оферт
                date_from=date_from
            )
            if not df1.empty:
                df1['Источник'] = 'zakupki.lenreg.ru'
                all_dfs.append(df1)
        except Exception as e:
            print(f"[main] ОШИБКА при парсинге zakupki.lenreg.ru: {e}")
            import traceback
            traceback.print_exc()
        
        # Парсинг второго сайта
        print("\n--- Парсинг estore.gz-spb.ru ---")
        try:
            df2 = parser2.search_purchases(
                query_text=query_list,
                date_from=date_from
            )
            if not df2.empty:
                df2['Источник'] = 'estore.gz-spb.ru'
                all_dfs.append(df2)
        except Exception as e:
            print(f"[main] ОШИБКА при парсинге estore.gz-spb.ru: {e}")
            import traceback
            traceback.print_exc()
        
        # Объединяем результаты
        if not all_dfs:
            print("\nНе найдено закупок для сохранения")
            return
        
        # Объединяем все DataFrame, приводя колонки к единому виду
        import pandas as pd
        
        # Определяем все возможные колонки
        all_columns = set()
        for df in all_dfs:
            all_columns.update(df.columns)
        
        # Приводим все DataFrame к единому набору колонок
        for i, df in enumerate(all_dfs):
            # Создаем копию DataFrame для безопасной модификации
            df_copy = df.copy()
            for col in all_columns:
                if col not in df_copy.columns:
                    df_copy[col] = None
            all_dfs[i] = df_copy
        
        # Объединяем
        df = pd.concat(all_dfs, ignore_index=True)
        
        # Упорядочиваем колонки
        preferred_order = ['Номер', 'Описание', 'Ссылка на документацию', 'Срок', 
                          'Срок окончания подачи оферт', 'Информация о контактном лице',
                          'Срок исполнения контракта', 'Стоимость', 'Заказчик', 'Статус', 'Источник', 'Дата парсинга']
        existing_cols = [col for col in preferred_order if col in df.columns]
        other_cols = [col for col in df.columns if col not in preferred_order]
        df = df[existing_cols + other_cols]
        
        # Добавляем колонку с номерами строк слева
        if '№' not in df.columns:
            df.insert(0, '№', range(1, len(df) + 1))
            print(f"Добавлена колонка '№' с номерами строк. Всего строк: {len(df)}")
        else:
            # Если колонка уже есть, перемещаем её в начало
            cols = list(df.columns)
            cols.remove('№')
            df = df[['№'] + cols]
        
        # Сохраняем в файл (используем первый парсер для сохранения)
        if output_format.lower() == 'excel':
            filename = parser1.save_to_excel(df)
        else:
            filename = parser1.save_to_csv(df)
        
        print(f"\nПарсинг завершен успешно!")
        print(f"Результаты сохранены в: {filename}")
        
        # Отправляем файл в Telegram, если настроено
        try:
            config_path = os.path.join(os.path.dirname(__file__), 'config.json')
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)
            
            telegram_config = config.get('telegram', {})
            if telegram_config.get('enabled', False):
                token = telegram_config.get('token')
                chat_id = telegram_config.get('chat_id')
                
                if token:
                    sender = TelegramSender(token, chat_id)
                    
                    # Если chat_id не указан, пытаемся получить его и показать доступные чаты
                    if not chat_id:
                        print("\n--- Информация о Telegram боте ---")
                        chat_info = sender.get_chat_info()
                        if chat_info['chats']:
                            print("Бот состоит в следующих чатах/группах:")
                            for chat in chat_info['chats']:
                                print(f"  - {chat['title']} (ID: {chat['id']}, Тип: {chat['type']})")
                            # Используем первый найденный чат
                            sender.chat_id = chat_info['chats'][0]['id']
                            print(f"\nИспользуется chat_id: {sender.chat_id}")
                            print("Чтобы использовать другой чат, укажите chat_id в config.json")
                        else:
                            print("Бот не найден ни в одном чате/группе.")
                            print("Добавьте бота в группу и отправьте ему любое сообщение, затем перезапустите парсер.")
                            return
                    
                    # Отправляем файл
                    caption = f"Закупки по запросу: '{query_text}'\nНайдено закупок: {len(df)}"
                    sender.send_file(filename, caption)
                else:
                    print("Telegram токен не указан в config.json")
            else:
                print("Отправка в Telegram отключена (enabled: false в config.json)")
        except Exception as e:
            print(f"Ошибка при отправке в Telegram: {e}")
            import traceback
            traceback.print_exc()
        
    except Exception as e:
        print(f"Ошибка при выполнении парсинга: {e}")
        import traceback
        traceback.print_exc()


def run_scheduler(query_text = None, output_format: str = "excel", interval_hours: int = 1, date_from: str = None):
    """Запускает планировщик для периодического выполнения парсинга"""
    print(f"Планировщик запущен. Парсинг будет выполняться каждые {interval_hours} час(ов)")
    print(f"Поисковый запрос: {query_text}")
    print(f"Формат вывода: {output_format}")
    if date_from:
        print(f"Фильтр по дате от: {date_from}")
    else:
        print(f"Фильтр по дате: не установлен (будут показаны все закупки)")
    print("Для остановки нажмите Ctrl+C\n")
    
    # Функция-обертка для планировщика
    def run_with_params():
        run_parsing(query_text, output_format, date_from)
    
    # Выполняем первый парсинг сразу
    run_parsing(query_text, output_format, date_from)
    
    # Настраиваем расписание
    if interval_hours == 1:
        schedule.every().hour.do(run_with_params)
    else:
        schedule.every(interval_hours).hours.do(run_with_params)
    
    
    # Запускаем цикл планировщика
    try:
        while True:
            schedule.run_pending()
            time.sleep(60)  # Проверяем каждую минуту
    except KeyboardInterrupt:
        print("\n\nПланировщик остановлен пользователем")


def main():
    """Главная функция с CLI интерфейсом"""
    parser = argparse.ArgumentParser(
        description='Парсер закупок с сайта zakupki.lenreg.ru',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Примеры использования:
  python main.py --query "проектирование" --once
  python main.py --query "строительство" --schedule --interval 2
  python main.py --query "ремонт" --format csv --schedule
        """
    )
    
    parser.add_argument(
        '--query', '-q',
        type=str,
        default=None,
        help='Текст для поиска закупок (по умолчанию: значение из config.json)'
    )
    
    parser.add_argument(
        '--format', '-f',
        type=str,
        choices=['excel', 'csv'],
        default='excel',
        help='Формат выходного файла (по умолчанию: excel)'
    )
    
    parser.add_argument(
        '--once', '-o',
        action='store_true',
        help='Выполнить парсинг один раз (без планировщика)'
    )
    
    parser.add_argument(
        '--schedule', '-s',
        action='store_true',
        help='Запустить планировщик для периодического выполнения'
    )
    
    parser.add_argument(
        '--interval', '-i',
        type=int,
        default=1,
        help='Интервал между запусками в часах (по умолчанию: 1)'
    )
    
    parser.add_argument(
        '--date-from', '-d',
        type=str,
        default=None,
        help='Дата начала фильтрации в формате MM/DD/YYYY HH:MM:SS (по умолчанию: текущая дата 00:00:00)'
    )
    
    args = parser.parse_args()
    
    if args.once:
        # Выполняем один раз
        run_parsing(args.query, args.format, args.date_from)
    elif args.schedule:
        # Запускаем планировщик
        run_scheduler(args.query, args.format, args.interval, args.date_from)
    else:
        # По умолчанию выполняем один раз
        print("Выполняется одноразовый парсинг. Используйте --schedule для периодического выполнения.")
        run_parsing(args.query, args.format, args.date_from)


if __name__ == "__main__":
    main()

