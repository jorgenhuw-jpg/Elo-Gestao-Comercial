"""Sessões guardadas no servidor.

O cookie carrega apenas um identificador opaco (sid). Nenhum dado de usuário,
empresa ou token trafega nem fica legível no navegador: o conteúdo vive na
tabela ``web_sessions`` do banco master, indexado por hash do próprio sid.
"""
import hashlib
import json
import re
import secrets
import time

from flask import request
from flask.sessions import SecureCookieSession, SessionInterface

SID_PATTERN = re.compile(r"[A-Za-z0-9_-]{32,128}")
MAX_SESSION_BYTES = 32 * 1024
PURGE_INTERVAL_SECONDS = 300


class ServerSideSession(SecureCookieSession):
    """Sessão que mantém o sid fora dos dados, para saber qual linha atualizar."""

    sid = None

    def rotate(self):
        """Descarta o conteúdo e força a emissão de um novo identificador.

        Usado no login: impede reuso de um sid anterior (session fixation).
        """
        self.clear()
        self.sid = None


class ServerSideSessionInterface(SessionInterface):
    session_class = ServerSideSession

    def __init__(self):
        self._last_purge = 0.0

    @staticmethod
    def _db():
        from .db import master_db
        return master_db()

    @staticmethod
    def _hash(sid):
        return hashlib.sha256(sid.encode("utf-8")).hexdigest()

    def _purge_expired(self):
        now = time.time()
        if now - self._last_purge < PURGE_INTERVAL_SECONDS:
            return
        self._last_purge = now
        db = self._db()
        db.execute("DELETE FROM web_sessions WHERE expires_at<=?", (now,))
        db.commit()

    def _drop(self, sid):
        db = self._db()
        db.execute("DELETE FROM web_sessions WHERE sid_hash=?", (self._hash(sid),))
        db.commit()

    def open_session(self, app, req):
        session = self.session_class()
        incoming = req.cookies.get(self.get_cookie_name(app))
        if not incoming or not SID_PATTERN.fullmatch(incoming):
            return session

        row = self._db().execute(
            "SELECT payload,expires_at FROM web_sessions WHERE sid_hash=?",
            (self._hash(incoming),),
        ).fetchone()
        if not row:
            return session
        if row["expires_at"] <= time.time():
            self._drop(incoming)
            return session
        try:
            data = json.loads(row["payload"])
        except ValueError:
            self._drop(incoming)
            return session
        if not isinstance(data, dict):
            self._drop(incoming)
            return session

        session.update(data)
        session.sid = incoming
        session.modified = False
        self._purge_expired()
        return session

    def save_session(self, app, session, response):
        name = self.get_cookie_name(app)
        domain = self.get_cookie_domain(app)
        path = self.get_cookie_path(app)
        secure = self.get_cookie_secure(app)
        httponly = self.get_cookie_httponly(app)
        samesite = self.get_cookie_samesite(app)
        partitioned = self.get_cookie_partitioned(app)
        incoming = request.cookies.get(name)
        if incoming and not SID_PATTERN.fullmatch(incoming):
            incoming = None

        if not dict(session):
            if session.sid or incoming:
                self._drop(session.sid or incoming)
            if incoming:
                response.delete_cookie(name, domain=domain, path=path, secure=secure,
                                       httponly=httponly, samesite=samesite, partitioned=partitioned)
            return

        lifetime = int(app.permanent_session_lifetime.total_seconds())
        now = time.time()
        sid = session.sid
        if not sid or not SID_PATTERN.fullmatch(sid):
            self._purge_expired()
            sid = secrets.token_urlsafe(32)
            session.sid = sid
        # Ao rotacionar (login/limpeza) a linha antiga precisa sair do banco.
        if incoming and incoming != sid:
            self._drop(incoming)

        serialized = json.dumps(dict(session), separators=(",", ":"), ensure_ascii=False, sort_keys=True)
        if len(serialized.encode("utf-8")) > MAX_SESSION_BYTES:
            raise RuntimeError("Sessão grande demais para ser gravada com segurança.")

        db = self._db()
        db.execute(
            "INSERT INTO web_sessions(sid_hash,payload,expires_at,created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(sid_hash) DO UPDATE SET payload=excluded.payload, expires_at=excluded.expires_at",
            (self._hash(sid), serialized, now + lifetime, now),
        )
        db.commit()

        if incoming != sid or session.modified:
            response.set_cookie(
                name, sid, max_age=lifetime, expires=now + lifetime, httponly=httponly,
                domain=domain, path=path, secure=secure, partitioned=partitioned, samesite=samesite,
            )
