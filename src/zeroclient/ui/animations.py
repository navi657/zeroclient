"""Цветовые утилиты и плавные переходы виджетов."""

from . import COLOR_BG_TERTIARY


def hex_to_rgb(value):
    value = (value or "#000000").lstrip("#")
    if len(value) == 3:
        value = "".join(char * 2 for char in value)
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))


def rgb_to_hex(rgb):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(val))) for val in rgb)


def blend_hex(color_a, color_b, alpha):
    a = hex_to_rgb(color_a)
    b = hex_to_rgb(color_b)
    mix = tuple(int(a[i] + (b[i] - a[i]) * alpha) for i in range(3))
    return rgb_to_hex(mix)


def animate_color_transition(widget, target_color, steps=8, delay=16):
    """Плавно меняет fg_color. Шагов немного: анимация не должна грузить Tk."""
    try:
        steps = max(1, int(steps))
        delay = max(1, int(delay))
        start_color = widget.cget("fg_color") if hasattr(widget, "cget") else COLOR_BG_TERTIARY
        previous = getattr(widget, "_anim_id", None)
        if previous:
            try:
                widget.after_cancel(previous)
            except Exception:
                pass
        widget._anim_id = None
        if start_color == target_color:
            return
        start = hex_to_rgb(start_color)
        end = hex_to_rgb(target_color)

        def _tick(index):
            if not widget.winfo_exists():
                return
            raw_progress = min(1.0, index / steps)
            progress = 1 - (1 - raw_progress) ** 2
            mixed = tuple(int(start[i] + (end[i] - start[i]) * progress) for i in range(3))
            try:
                widget.configure(fg_color=rgb_to_hex(mixed))
                if progress < 1.0:
                    widget._anim_id = widget.after(delay, _tick, index + 1)
                else:
                    widget._anim_id = None
            except Exception:
                pass

        widget._anim_id = widget.after(0, _tick, 1)
    except Exception:
        pass


def animate_position_transition(widget, target_y, steps=12, delay=12):
    """Плавно перемещает placed-виджет по вертикали."""
    try:
        steps = max(1, int(steps))
        delay = max(1, int(delay))
        start_y = widget.winfo_y()
        target_y = int(target_y)
        previous = getattr(widget, "_position_anim_id", None)
        if previous:
            try:
                widget.after_cancel(previous)
            except Exception:
                pass
        widget._position_anim_id = None
        if start_y == target_y:
            return

        def _tick(index):
            if not widget.winfo_exists():
                return
            progress = min(1.0, index / steps)
            eased = 1 - (1 - progress) ** 3
            y = round(start_y + (target_y - start_y) * eased)
            try:
                widget.place_configure(y=y)
                if progress < 1.0:
                    widget._position_anim_id = widget.after(delay, _tick, index + 1)
                else:
                    widget._position_anim_id = None
            except Exception:
                pass

        widget._position_anim_id = widget.after(0, _tick, 1)
    except Exception:
        pass
