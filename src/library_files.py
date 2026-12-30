"""Local library actions shared by both desktop panels."""
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox


def open_folder(parent, folder):
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.absolute()))):
            raise OSError(f'请手动打开目录：{folder}')
    except OSError as exc:
        QMessageBox.warning(parent, '无法打开文件夹', str(exc))


def create_file(path, write):
    """Never replace a local file, even if another import races us."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = path.open('xb')
    except FileExistsError:
        raise ValueError(f'已存在「{path.name}」，请改名后再导入。') from None
    try:
        with stream:
            write(stream)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
