"""ZeroClient — лаунчер Minecraft с прямым P2P-подключением по LAN.

Структура пакета:

- ``core``      — настройки, пути, версии, Modrinth, инстансы, servers.dat;
- ``services``  — установка контента и запуск игры (сеть/диск, фоновые задачи);
- ``ui``        — тема, шрифты, анимации, иконки (CustomTkinter);
- ``gui``       — десктопное окно (CustomTkinter) и пул фоновых задач;
- ``web``       — HTTP API + веб-интерфейс (``web/`` с index.html/app.js/styles.css);
- ``p2p``       — UDP NAT traversal, сигнализация и мост LAN-туннеля (``bridge``);
- ``signaling_server`` — отдельный WebSocket-сервер сигнализации;
- ``installer`` — установщик ZeroClient (``installer/web/`` — его интерфейс).
"""

__version__ = "1.1.0"
