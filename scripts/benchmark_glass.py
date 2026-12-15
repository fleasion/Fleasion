"""Time widget updates including posted paint events. Run once per style and scale."""

# ruff: file-ignore[private-member-access]

from __future__ import annotations

import argparse
import logging
import statistics
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from typing import TYPE_CHECKING, cast, override

from benchmark_proxy_ui import TrafficSource
from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QScrollArea, QTabWidget

from fleasion.appearance import STYLES
from fleasion.config import manager
from fleasion.gui import command_palette, glass
from fleasion.gui.proxy_tab import ProxyTrafficTab
from fleasion.gui.settings_tab import SettingsTab
from fleasion.gui.theme import ThemeManager

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from PySide6.QtCore import QRect
    from PySide6.QtGui import QPaintEvent
    from PySide6.QtWidgets import QWidget

    from fleasion.appearance import AppearanceStyle
    from fleasion.gui.proxy_tab import ProxyTrafficSource

log = logging.getLogger(__name__)


class PaintCounter(QObject):
    """Count paints and dirty pixels, including repeated paints in one update."""

    def __init__(self, widget: QWidget) -> None:
        super().__init__(widget)
        self.widget = widget
        self.paints = 0
        self.area = 0.0
        widget.installEventFilter(self)

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Paint:
            self.paints += 1
            # PySide exposes QRegion iteration at runtime only
            region = cast('Iterable[QRect]', cast('QPaintEvent', event).region())
            pixels = sum(rect.width() * rect.height() for rect in region)
            self.area += pixels / (self.widget.width() * self.widget.height())
        return False


def measure(
    name: str, iterations: int, counter: PaintCounter, action: Callable[[int], None]
) -> None:
    samples: list[float] = []
    warmup = 8
    for index in range(iterations + warmup):
        if index == warmup:
            counter.paints = 0
            counter.area = 0.0
        start = perf_counter_ns()
        action(index)
        # Layout and model updates can post a second repaint
        QCoreApplication.processEvents()
        QCoreApplication.processEvents()
        if index >= warmup:
            samples.append((perf_counter_ns() - start) / 1e6)
    log.info(
        '%-16s p50=%7.3f ms  p95=%7.3f ms  paints=%5.2f  dirty=%6.2f%%',
        name,
        statistics.median(samples),
        statistics.quantiles(samples, n=100, method='inclusive')[94],
        counter.paints / iterations,
        100 * counter.area / iterations,
    )


def show(window: QMainWindow, page: QWidget) -> None:
    window.setCentralWidget(page)
    window.resize(1200, 800)
    window.show()
    for _ in range(8):
        QCoreApplication.processEvents()


def benchmark(config: manager.ConfigManager, iterations: int) -> None:
    window = QMainWindow()
    glass.theme.prepare(window)
    source = TrafficSource(1000)
    traffic = ProxyTrafficTab(None, cast('ProxyTrafficSource', source))
    traffic._poll_timer.stop()  # pyright: ignore[reportPrivateUsage]
    traffic._preserve_save_timer.stop()  # pyright: ignore[reportPrivateUsage]
    glass.theme.attach(window)
    show(window, traffic)
    table = traffic.ui.trafficTable
    counter = PaintCounter(table.viewport())
    bar = table.verticalScrollBar()
    bar.setValue(0)
    cell = table.item(2, 3)
    if cell is None:
        msg = 'Missing traffic row'
        raise RuntimeError(msg)

    def refresh(_index: int) -> None:
        entry = source.entries.pop(0)
        entry['id'] += len(source.entries) + 1
        source.entries.append(entry)
        traffic._refresh_traffic()  # pyright: ignore[reportPrivateUsage]

    def resize(index: int) -> None:
        window.resize(1200 + index % 2 * 20, 800 + index % 2 * 10)

    log.info(
        '%s, %s, scale %.2f',
        config.appearance_style,
        QApplication.platformName(),
        window.devicePixelRatioF(),
    )
    measure('Cell', iterations, counter, lambda i: cell.setText(f'value {i}'))
    measure('Scroll row', iterations, counter, lambda i: bar.setValue(1 + i % bar.maximum()))
    measure('Window update', iterations, counter, lambda _: window.update())
    measure('Resize', iterations, counter, resize)
    measure('Refresh', iterations, counter, refresh)
    window.takeCentralWidget()
    settings = SettingsTab(config)
    show(window, settings)
    area = settings.findChild(QScrollArea)
    if area is None or (content := area.widget()) is None:
        msg = 'Missing settings content'
        raise RuntimeError(msg)
    panel = PaintCounter(content)
    scroll = area.verticalScrollBar()
    measure(
        'Settings scroll',
        iterations,
        panel,
        lambda i: scroll.setValue((15 * (i + 1)) % scroll.maximum()),
    )
    scroll.setValue(0)
    combo = settings._language_combo  # pyright: ignore[reportPrivateUsage]
    measure('Hover input', iterations, panel, lambda i: QTest.mouseMove(combo if i % 2 else window))
    window.takeCentralWidget()
    tabs = QTabWidget()
    tabs.addTab(settings, 'Settings')
    tabs.addTab(traffic, 'Traffic')
    command_palette.fade_tabs(tabs)
    show(window, tabs)
    measure('Tab switch', iterations, PaintCounter(tabs), lambda i: tabs.setCurrentIndex(1 - i % 2))
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--style', choices=STYLES, default='Glass')
    parser.add_argument('--iterations', type=int, default=48)
    args = parser.parse_args()
    if args.iterations < 2:
        parser.error('At least two iterations are required')
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    app = QApplication([])
    style = cast('AppearanceStyle', args.style)
    with TemporaryDirectory() as folder:
        manager.CONFIG_DIR = Path(folder)
        manager.CONFIG_FILE = Path(folder) / 'settings.json'
        manager.CONFIGS_FOLDER = Path(folder) / 'configs'
        config = manager.ConfigManager()
        config.settings.update(appearance_style=style, color_mode='Dark', accent_color='Ice')
        ThemeManager.apply_appearance(style, 'Dark', 'Ice')
        benchmark(config, args.iterations)
        app.processEvents()


if __name__ == '__main__':
    main()
