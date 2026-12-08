"""Цвета, шрифты и общие фабрики виджетов CustomTkinter.

Шрифты кэшируются: один и тот же CTkFont переиспользуется всеми карточками —
это заметно ускоряет построение длинных списков.
"""

import customtkinter as ctk

# --- ЦВЕТА ---
COLOR_BG_MAIN = "#16181c"
COLOR_BG_SECONDARY = "#27292e"
COLOR_BG_TERTIARY = "#1e2029"
COLOR_BORDER = "#35383f"
COLOR_TEXT_PRIMARY = "#e8eaed"
COLOR_TEXT_SECONDARY = "#9ca3af"
COLOR_TEXT_ACCENT = "#ffffff"
COLOR_BUTTON = "#f5f5f5"
COLOR_BUTTON_HOVER = "#e0e0e0"
COLOR_ACCENT_MUTED = "#6b7280"
COLOR_SUCCESS = "#3fb950"
COLOR_DANGER = "#f85149"
COLOR_ON_BUTTON = "#000000"

FAMILY = "Segoe UI"
_fonts = {}


def font(size=11, weight="normal", family=FAMILY):
    """Кэшированный CTkFont (создание шрифта — самая дорогая часть виджета)."""
    key = (family, size, weight)
    cached = _fonts.get(key)
    if cached is None:
        cached = ctk.CTkFont(family=family, size=size, weight=weight)
        _fonts[key] = cached
    return cached


def configure_appearance():
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")


def card_frame(parent, **overrides):
    """Фабрики для повторяющихся стилей фреймов."""
    options = {
        "corner_radius": 12,
        "fg_color": COLOR_BG_SECONDARY,
        "border_width": 1,
        "border_color": COLOR_BORDER,
    }
    options.update(overrides)
    return ctk.CTkFrame(parent, **options)


def panel_frame(parent, **overrides):
    return card_frame(parent, **overrides)


def combo_box(parent, values, variable=None, command=None, **overrides):
    options = {
        "width": 320,
        "height": 38,
        "values": values,
        "state": "readonly",
        "font": font(11, "bold"),
        "fg_color": COLOR_BG_TERTIARY,
        "border_color": COLOR_BORDER,
        "button_color": COLOR_BORDER,
        "button_hover_color": COLOR_ACCENT_MUTED,
        "text_color": COLOR_TEXT_PRIMARY,
        "corner_radius": 10,
        "dropdown_font": font(11),
    }
    if variable is not None:
        options["variable"] = variable
    if command is not None:
        options["command"] = command
    options.update(overrides)
    return ctk.CTkComboBox(parent, **options)


def accent_button(parent, text, command, width=110, height=30, danger=False, **overrides):
    options = {
        "text": text,
        "width": width,
        "height": height,
        "font": font(10, "bold"),
        "fg_color": COLOR_DANGER if danger else COLOR_BUTTON,
        "hover_color": "#da3633" if danger else COLOR_BUTTON_HOVER,
        "text_color": COLOR_TEXT_PRIMARY if danger else COLOR_ON_BUTTON,
        "corner_radius": 8,
        "command": command,
    }
    options.update(overrides)
    return ctk.CTkButton(parent, **options)
