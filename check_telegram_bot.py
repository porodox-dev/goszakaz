"""
Скрипт для проверки, в каких группах состоит Telegram бот
"""
from telegram_sender import TelegramSender
import json
import os

def main():
    # Загружаем конфиг
    config_path = os.path.join(os.path.dirname(__file__), 'config.json')
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)
    except FileNotFoundError:
        print(f"Файл {config_path} не найден")
        return
    
    telegram_config = config.get('telegram', {})
    token = telegram_config.get('token')
    
    if not token:
        print("Telegram токен не указан в config.json")
        return
    
    print("Проверка Telegram бота...")
    print(f"Токен: {token[:20]}...")
    print()
    
    sender = TelegramSender(token)
    chat_info = sender.get_chat_info()
    
    print("=" * 60)
    print("Информация о чатах/группах:")
    print("=" * 60)
    
    if chat_info['chats']:
        print(f"\nНайдено чатов/групп: {len(chat_info['chats'])}\n")
        for i, chat in enumerate(chat_info['chats'], 1):
            print(f"{i}. {chat['title']}")
            print(f"   ID: {chat['id']}")
            print(f"   Тип: {chat['type']}")
            if chat['username']:
                print(f"   Username: @{chat['username']}")
            print()
        
        print("=" * 60)
        print("Рекомендация:")
        print(f"Добавьте в config.json в секцию 'telegram' поле 'chat_id': '{chat_info['chats'][0]['id']}'")
        print("=" * 60)
    else:
        print("\nБот не найден ни в одном чате/группе.")
        print("\nЧтобы добавить бота в группу:")
        print("1. Создайте группу в Telegram")
        print("2. Добавьте бота @porodox_goszakaz_bot в группу")
        print("3. Отправьте боту любое сообщение в группе")
        print("4. Запустите этот скрипт снова")
        print("=" * 60)

if __name__ == "__main__":
    main()


