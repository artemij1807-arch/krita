# SPDX-License-Identifier: GPL-3.0-or-later
try:
    from PyQt6.QtCore import QByteArray, QBuffer, QIODevice, QPointF, QTimer, QUuid, Qt
    from PyQt6.QtGui import QColor, QImage, QPainterPath
    from PyQt6.QtWidgets import QMessageBox
except ImportError:
    from PyQt5.QtCore import QByteArray, QBuffer, QIODevice, QPointF, QTimer, QUuid, Qt
    from PyQt5.QtGui import QColor, QImage, QPainterPath
    from PyQt5.QtWidgets import QMessageBox
