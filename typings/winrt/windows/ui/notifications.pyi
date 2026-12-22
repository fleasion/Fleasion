from winrt.windows.data.xml.dom import XmlDocument

class ToastNotification:
    def __init__(self, content: XmlDocument, /) -> None: ...

class ToastNotifier:
    def show(self, notification: ToastNotification, /) -> None: ...

class ToastNotificationManager:
    @staticmethod
    def create_toast_notifier_with_id(application_id: str, /) -> ToastNotifier: ...
