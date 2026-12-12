import os
import json
import sqlalchemy as sa
from sqlalchemy.orm import declarative_base, relationship, sessionmaker
import vk_api
from vk_api.bot_longpoll import VkBotLongPoll, VkBotEventType

VK_TOKEN = os.environ.get("VK_TOKEN", "")
VK_GROUP_ID = os.environ.get("VK_GROUP_ID", "")

if not VK_TOKEN or not VK_GROUP_ID:
    try:
        from personal_data import TOKEN as VK_TOKEN, GROUP_ID as VK_GROUP_ID
    except ImportError:
        raise SystemExit(
            "Не найдены VK_TOKEN и VK_GROUP_ID.\n"
            "Задайте переменные окружения VK_TOKEN, VK_GROUP_ID\n"
            "или создайте personal_data.py:\n"
            "    TOKEN = 'vk1.a....'\n"
            "    GROUP_ID = 123456789"
        )

os.makedirs("db", exist_ok=True)
Base = declarative_base()

class User(Base):
    __tablename__ = "users"
    id = sa.Column(sa.Integer, primary_key=True)
    vk_id = sa.Column(sa.BigInteger, unique=True, nullable=False)
    state = sa.Column(sa.String, default="menu") 
    tasks = relationship(
        "Task", back_populates="user", cascade="all, delete-orphan"
    )

class Task(Base):
    __tablename__ = "tasks"
    id = sa.Column(sa.Integer, primary_key=True)
    user_id = sa.Column(sa.Integer, sa.ForeignKey("users.id"), nullable=False)
    text = sa.Column(sa.Text, nullable=False)
    is_done = sa.Column(sa.Boolean, default=False, nullable=False)
    user = relationship("User", back_populates="tasks")

engine = sa.create_engine("sqlite:///db/tasks.db", echo=False)
Session = sessionmaker(bind=engine)
Base.metadata.create_all(engine)

vk_session = vk_api.VkApi(token=VK_TOKEN, api_version='5.199')
vk = vk_session.get_api()
longpoll = VkBotLongPoll(vk_session, int(VK_GROUP_ID))


def send(user_id, text, keyboard=None):
    params = {"user_id": user_id, "message": text, "random_id": 0}
    if keyboard is not None:
        
        params["keyboard"] = json.dumps(keyboard, ensure_ascii=False)
    try:
        vk.messages.send(**params)
    except Exception as e:
        print(f"Ошибка при отправке сообщения пользователю {user_id}: {e}")
def get_or_create_user(session, vk_id):
    user = session.scalars(sa.select(User).where(User.vk_id == vk_id)).first()
    if user is None:
        user = User(vk_id=vk_id)
        session.add(user)
        session.commit()
    return user

def is_private(event):
    """Проверка, что сообщение пришло в личку (peer_id == from_id)."""
    msg = event.obj.message
    return msg.get('peer_id') == msg.get('from_id')

def make_keyboard():
    return {
        "one_time": False,
        "buttons": [
            [{"action": {"type": "text", "label": "Добавить"}, "color": "primary"}],
            [{"action": {"type": "text", "label": "Задачи"}, "color": "secondary"}],
            [{"action": {"type": "text", "label": "Помощь"}, "color": "secondary"}],
        ],
    }

HELP_TEXT = (
    "Доступные команды:\n"
    "• старт — приветствие\n"
    "• помощь — эта справка\n"
    "• добавить <текст> — создать задачу\n"
    "• задачи — список ваших задач\n"
    "• выполнить <номер> — отметить выполненной\n"
    "• удалить <номер> — удалить задачу\n"
    "• статистика — сводка по задачам\n"
    "• отмена — отменить ввод задачи"
)

def handle(event):
    msg = event.obj.message
    vk_id = msg.get('from_id')
    text = (msg.get('text') or "").strip()
    low = text.lower()

    with Session() as session:
        user = get_or_create_user(session, vk_id)

        if not is_private(event) and low not in ("старт", "помощь", "начать"):
            send(vk_id, "Личные задачи доступны только в личных сообщениях сообщества.")
            return

        if user.state == "awaiting_task":
            if low == "отмена":
                user.state = "menu"
                session.commit()
                send(vk_id, "Ввод задачи отменён.")
                return
            
            task_text = text  
            if not task_text:
                send(vk_id, "Пустой текст задачи не допускается.")
                return
                
            task = Task(user=user, text=task_text)
            session.add(task)
            user.state = "menu"  
            session.commit()
            send(vk_id, f"Задача №{task.id} добавлена.", keyboard=make_keyboard())
            return

        if low in ("старт", "начать", "/start"):
            send(
                vk_id,
                "Привет! Я бот для хранения задач. Напиши «помощь».",
                keyboard=make_keyboard(),
            )
            return

        if low in ("помощь", "/help", "help"):
            send(vk_id, HELP_TEXT, keyboard=make_keyboard())
            return

        if low == "добавить":
            user.state = "awaiting_task"
            session.commit()
            send(vk_id, "Пришли текст задачи (или напиши «отмена»).")
            return

        if low.startswith("добавить "):
            task_text = text[len("добавить "):].strip()
            if not task_text:
                send(vk_id, "Пустой текст задачи не допускается.")
                return
            task = Task(user=user, text=task_text)
            session.add(task)
            session.commit()
            send(vk_id, f"Задача №{task.id} добавлена.")
            return

        if low == "задачи":
            tasks = session.scalars(
                sa.select(Task).where(Task.user_id == user.id).order_by(Task.id)
            ).all()
            if not tasks:
                send(vk_id, "У вас пока нет задач.")
                return
            lines = [
                f"{t.id}. [{'x' if t.is_done else ' '}] {t.text}" for t in tasks
            ]
            send(vk_id, "\n".join(lines))
            return

        if low.startswith("выполнить"):
            parts = text.split(maxsplit=1)
            if len(parts) < 2 or not parts[1].strip().isdigit():
                send(vk_id, "Некорректный номер задачи.")
                return
            task_id = int(parts[1].strip())
            task = session.scalars(
                sa.select(Task).where(Task.id == task_id, Task.user_id == user.id)
            ).first()
            if task is None:
                send(vk_id, "Задача не найдена.")
                return
            task.is_done = True
            session.commit()
            send(vk_id, f"Задача №{task.id} выполнена.")
            return

        if low.startswith("удалить"):
            parts = text.split(maxsplit=1)
            if len(parts) < 2 or not parts[1].strip().isdigit():
                send(vk_id, "Некорректный номер задачи.")
                return
            task_id = int(parts[1].strip())
            task = session.scalars(
                sa.select(Task).where(Task.id == task_id, Task.user_id == user.id)
            ).first()
            if task is None:
                send(vk_id, "Задача не найдена.")
                return
            session.delete(task)
            session.commit()
            send(vk_id, f"Задача №{task_id} удалена.")
            return

        if low == "статистика":
            total = session.scalar(
                sa.select(sa.func.count(Task.id)).where(Task.user_id == user.id)
            ) or 0
            done = session.scalar(
                sa.select(sa.func.count(Task.id)).where(
                    Task.user_id == user.id, Task.is_done.is_(True)
                )
            ) or 0
            send(
                vk_id,
                f"Всего: {total}\nВыполнено: {done}\nОсталось: {total - done}",
            )
            return

        send(vk_id, "Неизвестная команда. Напиши «помощь».")

def main():
    print("Бот запущен...")
    for event in longpoll.listen():
        if event.type == VkBotEventType.MESSAGE_NEW:
            msg_obj = getattr(event.obj, 'message', {})
            if not msg_obj or not msg_obj.get('text'):
                continue
            print(f"Пришло сообщение от {msg_obj.get('from_id')}: {msg_obj.get('text')}")
            
            try:
                handle(event)
            except Exception as e:
                print("Ошибка обработки:", e)

if __name__ == "__main__":
    main()
