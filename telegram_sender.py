"""
Модуль для отправки файлов через Telegram бота
"""
import requests
import os
from typing import Optional


class TelegramSender:
    """Класс для отправки файлов через Telegram бота"""
    
    def __init__(self, token: str, chat_id: Optional[str] = None):
        """
        Инициализация Telegram отправителя
        
        Args:
            token: Токен Telegram бота
            chat_id: ID чата или группы (если None, будет получен автоматически)
        """
        self.token = token
        self.api_url = f"https://api.telegram.org/bot{token}"
        self.chat_id = chat_id
        
        # Если chat_id не указан, пытаемся получить его из последних обновлений
        if not self.chat_id:
            self.chat_id = self._get_chat_id_from_updates()
    
    def _get_chat_id_from_updates(self) -> Optional[str]:
        """Получает chat_id из последних обновлений бота"""
        try:
            response = requests.get(f"{self.api_url}/getUpdates", timeout=10)
            if response.status_code == 200:
                data = response.json()
                if data.get('ok') and data.get('result'):
                    # Ищем последнее сообщение или обновление
                    for update in reversed(data['result']):
                        # Проверяем сообщение
                        if 'message' in update:
                            chat = update['message'].get('chat', {})
                            if chat.get('id'):
                                return str(chat['id'])
                        # Проверяем добавление в группу
                        if 'my_chat_member' in update:
                            chat = update['my_chat_member'].get('chat', {})
                            if chat.get('id'):
                                return str(chat['id'])
                        # Проверяем обновление участников группы
                        if 'chat_member' in update:
                            chat = update['chat_member'].get('chat', {})
                            if chat.get('id'):
                                return str(chat['id'])
        except Exception as e:
            print(f"Ошибка при получении chat_id: {e}")
        return None
    
    def get_chat_info(self) -> dict:
        """Получает информацию о чатах, в которых состоит бот"""
        chats = []
        try:
            response = requests.get(f"{self.api_url}/getUpdates", timeout=10)
            if response.status_code == 200:
                data = response.json()
                if data.get('ok') and data.get('result'):
                    seen_chats = set()
                    for update in data['result']:
                        chat_info = None
                        # Различные типы обновлений
                        if 'message' in update:
                            chat_info = update['message'].get('chat', {})
                        elif 'my_chat_member' in update:
                            chat_info = update['my_chat_member'].get('chat', {})
                        elif 'chat_member' in update:
                            chat_info = update['chat_member'].get('chat', {})
                        
                        if chat_info and chat_info.get('id'):
                            chat_id = str(chat_info['id'])
                            if chat_id not in seen_chats:
                                seen_chats.add(chat_id)
                                chats.append({
                                    'id': chat_id,
                                    'type': chat_info.get('type', 'unknown'),
                                    'title': chat_info.get('title') or chat_info.get('first_name', 'Unknown'),
                                    'username': chat_info.get('username', '')
                                })
        except Exception as e:
            print(f"Ошибка при получении информации о чатах: {e}")
        
        return {'chats': chats, 'current_chat_id': self.chat_id}
    
    def send_file(self, file_path: str, caption: str = "") -> bool:
        """
        Отправляет файл в Telegram
        
        Args:
            file_path: Путь к файлу для отправки
            caption: Подпись к файлу
            
        Returns:
            True если успешно, False в противном случае
        """
        if not self.chat_id:
            print("Ошибка: chat_id не установлен. Добавьте бота в группу и отправьте ему сообщение.")
            return False
        
        # Убеждаемся, что chat_id - строка
        chat_id = str(self.chat_id)
        
        if not os.path.exists(file_path):
            print(f"Ошибка: файл {file_path} не найден")
            return False
        
        try:
            with open(file_path, 'rb') as file:
                files = {'document': (os.path.basename(file_path), file)}
                data = {
                    'chat_id': chat_id,
                    'caption': caption[:1024] if caption else ''  # Ограничение Telegram на длину подписи
                }
                
                response = requests.post(
                    f"{self.api_url}/sendDocument",
                    files=files,
                    data=data,
                    timeout=30
                )
                
                if response.status_code == 200:
                    result = response.json()
                    if result.get('ok'):
                        print(f"Файл успешно отправлен в Telegram (chat_id: {self.chat_id})")
                        return True
                    else:
                        print(f"Ошибка Telegram API: {result.get('description', 'Unknown error')}")
                        return False
                else:
                    print(f"Ошибка HTTP {response.status_code}: {response.text}")
                    return False
        except Exception as e:
            print(f"Ошибка при отправке файла: {e}")
            import traceback
            traceback.print_exc()
            return False
    
    def send_message(self, text: str) -> bool:
        """
        Отправляет текстовое сообщение в Telegram
        
        Args:
            text: Текст сообщения
            
        Returns:
            True если успешно, False в противном случае
        """
        if not self.chat_id:
            print("Ошибка: chat_id не установлен. Добавьте бота в группу и отправьте ему сообщение.")
            return False
        
        # Убеждаемся, что chat_id - строка
        chat_id = str(self.chat_id)
        
        try:
            response = requests.post(
                f"{self.api_url}/sendMessage",
                json={
                    'chat_id': chat_id,
                    'text': text[:4096]  # Ограничение Telegram на длину сообщения
                },
                timeout=10
            )
            
            if response.status_code == 200:
                result = response.json()
                if result.get('ok'):
                    return True
                else:
                    print(f"Ошибка Telegram API: {result.get('description', 'Unknown error')}")
                    return False
            else:
                print(f"Ошибка HTTP {response.status_code}: {response.text}")
                return False
        except Exception as e:
            print(f"Ошибка при отправке сообщения: {e}")
            return False


