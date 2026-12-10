"""Ponto de entrada compatível com Gunicorn: wsgi:app"""
from app import create_app

app = create_app()
