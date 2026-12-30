"""Raster QWidget backed by an offscreen OpenGL framebuffer.

The renderer deliberately keeps OpenGL out of the native dashboard window.
Some Windows/driver combinations render a QOpenGLWindow child framebuffer
correctly but present that native child as solid black. Rendering into an
FBO on a QOffscreenSurface and painting the resulting QImage through the
normal QWidget raster path avoids both that presentation issue and the
QOpenGLWidget top-level-window recreation behavior.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, override

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QImage,
    QOffscreenSurface,
    QOpenGLContext,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QSurfaceFormat,
    QTransform,
)
from PySide6.QtOpenGL import QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat
from PySide6.QtWidgets import QWidget

from fleasion.localization import tr
from fleasion.utils.logging import log_buffer

from .gl import GL

if TYPE_CHECKING:
    import numpy.typing as npt


class OffscreenOpenGLWidget(QWidget):
    """QWidget that renders OpenGL offscreen and presents it as a raster image."""

    frame_presented = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(120, 120)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

        self._requested_gl_format = QSurfaceFormat()
        self._gl_context: QOpenGLContext | None = None
        self._gl_surface: QOffscreenSurface | None = None
        self._gl_fbo: QOpenGLFramebufferObject | None = None
        self._gl_initialized = False
        self._gl_render_size = (0, 0)
        self._frame_image = QImage()
        self._pixels: npt.NDArray[np.uint8] | None = None
        self._resolve_fbo: QOpenGLFramebufferObject | None = None
        self._offscreen_error_logged = False
        self._rendering = False

    def setFormat(self, fmt: QSurfaceFormat) -> None:
        """Store the requested context format until the first rendered frame."""
        if self._gl_context is not None:
            log_buffer.log('OpenGL', 'Ignoring GL format change after context creation')
            return
        self._requested_gl_format = QSurfaceFormat(fmt)

    def context(self) -> QOpenGLContext | None:
        return self._gl_context

    def defaultFramebufferObject(self) -> int:
        return self._gl_fbo.handle() if self._gl_fbo is not None else 0

    def isExposed(self) -> bool:
        """Compatibility helper for diagnostics retained from QOpenGLWindow."""
        return self.isVisible() and self.window().isVisible()

    def makeCurrent(self) -> bool:
        if not self._ensure_context() or self._gl_context is None or self._gl_surface is None:
            return False
        return bool(self._gl_context.makeCurrent(self._gl_surface))

    def doneCurrent(self) -> None:
        if self._gl_context is not None:
            self._gl_context.doneCurrent()

    def _ensure_context(self) -> bool:
        if self._gl_context is not None:
            return self._gl_context.isValid()

        context = QOpenGLContext(self)
        context.setFormat(self._requested_gl_format)
        if not context.create() or not context.isValid():
            msg = 'Could not create offscreen OpenGL context'
            raise RuntimeError(msg)

        surface = QOffscreenSurface()
        surface.setFormat(context.format())
        surface.create()
        if not surface.isValid():
            msg = 'Could not create offscreen OpenGL surface'
            raise RuntimeError(msg)

        self._gl_context = context
        self._gl_surface = surface
        if not context.makeCurrent(surface):
            msg = 'Could not make offscreen OpenGL context current'
            raise RuntimeError(msg)
        try:
            self.initializeGL()
            self._gl_initialized = True
        finally:
            context.doneCurrent()
        return True

    def _ensure_fbo(self, width: int, height: int) -> None:
        if self._gl_context is None:
            msg = 'OpenGL context is not available'
            raise RuntimeError(msg)

        width = max(1, int(width))
        height = max(1, int(height))
        if self._gl_fbo is not None and self._gl_render_size == (width, height):
            return

        self._gl_fbo = None
        fbo_format = QOpenGLFramebufferObjectFormat()
        fbo_format.setAttachment(QOpenGLFramebufferObject.Attachment.CombinedDepthStencil)
        fbo_format.setSamples(max(0, self._gl_context.format().samples()))
        fbo = QOpenGLFramebufferObject(width, height, fbo_format)
        if not fbo.isValid():
            msg = f'Could not create {width}x{height} OpenGL framebuffer'
            raise RuntimeError(msg)
        self._gl_fbo = fbo
        self._gl_render_size = (width, height)
        self.resizeGL(width, height)

    def _render_to_image(self) -> QImage:
        if not self._ensure_context() or self._gl_context is None or self._gl_surface is None:
            msg = 'OpenGL context is unavailable'
            raise RuntimeError(msg)
        if not self._gl_context.makeCurrent(self._gl_surface):
            msg = 'Could not make offscreen OpenGL context current'
            raise RuntimeError(msg)

        try:
            # In the screen's own pixels, which outnumber the widget's on a scaled screen
            ratio = self.devicePixelRatioF()
            self._ensure_fbo(round(self.width() * ratio), round(self.height() * ratio))
            if self._gl_fbo is None:
                msg = 'OpenGL framebuffer was not initialized'
                raise RuntimeError(msg)
            if not self._gl_fbo.bind():
                msg = 'Could not bind offscreen OpenGL framebuffer'
                raise RuntimeError(msg)
            try:
                self.paintGL()
                return self._read_frame(self._gl_fbo)
            finally:
                self._gl_fbo.release()
        finally:
            self._gl_context.doneCurrent()

    def _read_frame(self, fbo: QOpenGLFramebufferObject) -> QImage:
        """Read the rendered frame into the reused frame image, bottom row first as OpenGL keeps it.

        Reading BGRA into an RGB32 image needs no per-pixel conversion, and
        reusing the buffer saves an allocation a frame.
        """
        width, height = self._gl_render_size
        if fbo.format().samples() > 0:
            # Multisampled pixels can't be read directly, so resolve them first
            resolve = self._resolve_fbo
            if resolve is None or resolve.size() != fbo.size():
                resolve = QOpenGLFramebufferObject(width, height)
                self._resolve_fbo = resolve
            QOpenGLFramebufferObject.blitFramebuffer(resolve, fbo)
            resolve.bind()
        pixels = self._pixels
        if pixels is None or pixels.shape[:2] != (height, width):
            pixels = np.empty((height, width, 4), dtype=np.uint8)
            self._pixels = pixels
            self._frame_image = QImage(
                pixels.data, width, height, width * 4, QImage.Format.Format_RGB32
            )
        GL.glReadPixels(0, 0, width, height, GL.GL_BGRA, GL.GL_UNSIGNED_BYTE, pixels)
        return self._frame_image

    @override
    def paintEvent(self, _event: QPaintEvent) -> None:
        if self._rendering:
            return
        self._rendering = True
        try:
            try:
                self._frame_image = self._render_to_image()
            except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
                if not self._offscreen_error_logged:
                    self._offscreen_error_logged = True
                    log_buffer.log(
                        'OpenGL',
                        f'Offscreen raster presentation failed: {type(exc).__name__}: {exc}',
                    )

            painter = QPainter(self)
            try:
                if self._frame_image.isNull():
                    # An opaque backing, rather than the glass window's backdrop
                    background = self.palette().base().color()
                    background.setAlpha(255)
                    painter.fillRect(self.rect(), background)
                    painter.setPen(self.palette().windowText().color())
                    painter.drawText(
                        self.rect(),
                        Qt.AlignmentFlag.AlignCenter,
                        tr('ui.cache.scene.preview_unavailable'),
                    )
                else:
                    # The frame is opaque and stored bottom row first
                    painter.setTransform(QTransform(1, 0, 0, -1, 0, self.height()))
                    painter.drawImage(self.rect(), self._frame_image)
            finally:
                painter.end()

            if not self._frame_image.isNull():
                self.frame_presented.emit()
        finally:
            self._rendering = False

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.update()

    @override
    def closeEvent(self, event: QCloseEvent) -> None:
        context = self._gl_context
        surface = self._gl_surface
        if context is not None and surface is not None:
            try:
                context.makeCurrent(surface)
                self._gl_fbo = None
                self._resolve_fbo = None
            except RuntimeError:
                pass
            finally:
                try:
                    context.doneCurrent()
                except RuntimeError:
                    pass
        if surface is not None:
            try:
                surface.destroy()
            except RuntimeError:
                pass
        self._gl_surface = None
        self._gl_context = None
        super().closeEvent(event)

    # Hooks implemented by the concrete renderer classes.
    def initializeGL(
        self,
    ) -> None:  # pragma: no cover - abstract hook
        raise NotImplementedError

    def resizeGL(self, width: int, height: int) -> None:  # pragma: no cover - abstract hook
        raise NotImplementedError

    def paintGL(
        self,
    ) -> None:  # pragma: no cover - abstract hook
        raise NotImplementedError
