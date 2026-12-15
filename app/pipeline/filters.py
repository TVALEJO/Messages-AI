"""Últimos filtros antes de enviar y limpieza de la transcripción (ideas del chatbot de Moonly Stream)."""
from __future__ import annotations

import re

# Frases que Whisper «oye» cuando solo hay música o silencio
_HALLUCINATION = re.compile(
    r"amara\.org|subt[ií]tulos? (realizados?|por|creados?)|gracias por ver|suscr[ií]bete al canal|"
    r"thanks for watching|♪", re.I)
_SENTENCES = re.compile(r"(?<=[.!?…])\s+")

_UNSAFE = re.compile(
    r"\b(verga|pene|polla|follar\w*|put[ao]s?|sexo|sexual\w*|porno\w*|tetas?|nalgas?|vagina|co[ñn]o|"
    r"marica|maric[oó]n|maricones|retrasad[ao]s?|mog[oó]lic[ao]s?|suicid\w*|viola(r|dor\w*|ci[oó]n)|nazis?|hitler)\b",
    re.I)
_CONFUSED = re.compile(
    r"\b(no entiendo|no entend[ií]|no se entiende|qu[eé] significa|qu[eé] quiere decir)\b", re.I)
_META = re.compile(r"\b(transcripci[oó]n|como (una )?ia\b|modelo de lenguaje|mis instrucciones)", re.I)
_SCREEN = re.compile(r"\d+\s*[-–]\s*\d+|\d{1,2}:\d{2}|\b(en pantalla|en el reloj|el marcador)\b", re.I)
MAX_WORDS = 14
_DANGLING_ES = re.compile(r"\b(el|la|los|las|un|una|de|del|que|y|o|en|con|por|para|al|su|pero)$", re.I)


def clean_transcript(text: str) -> str:
    """Quita las frases inventadas por Whisper y deja el resto."""
    return " ".join(p for p in _SENTENCES.split(text.strip()) if p and not _HALLUCINATION.search(p)).strip()


def reject_reason(text: str, language: str = "español") -> str | None:
    """Motivo para no enviar el comentario, o None si está bien."""
    if _UNSAFE.search(text):
        return "Tema delicado o vulgar"
    if _CONFUSED.search(text) or _META.search(text):
        return "No aporta nada al chat"
    if _SCREEN.search(text):
        return "Solo lee datos de la pantalla"
    if len(text.split()) > MAX_WORDS:
        return "Demasiado largo"
    spanish = language.strip().lower().startswith(("es", "cast"))
    if spanish and _DANGLING_ES.search(re.sub(r"[^\w\s]", "", text).strip()):
        return "Frase incompleta"
    return None
