"""WSGI 入口。生产用 gunicorn / uwsgi：
    gunicorn -w 2 -b 0.0.0.0:8765 wsgi:app
"""
from trace_big_a import create_app

app = create_app()
