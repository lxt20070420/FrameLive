"""Explicit named snapshots, separate from the auto-saved working copy."""
import json
import os
from pathlib import Path
import tempfile
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QListWidget,
                               QMessageBox, QPushButton, QInputDialog)


def write_json(path, data):
    path.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def profile_path(folder,name):
    name = name.strip()
    if (not name or len(name)>40 or name.endswith('.') or
            any(c in '<>:"/\\|?*' or ord(c)<32 for c in name) or
            name.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*('COM'+str(i) for i in range(10)),
                                          *('LPT'+str(i) for i in range(10))}):
        raise ValueError('名称须为 1–40 个字符，不能包含路径或特殊符号。')
    return folder/(name+'.json')


class Profiles(QDialog):
    def __init__(self,parent,folder,current):
        super().__init__(parent)
        self.folder = folder
        self.current = current
        self.selected = None
        self.setWindowTitle('配置管理')
        self.setStyleSheet("""
            QListWidget, QLineEdit { color:#edf4ff; background:#101925; border:1px solid #35475d;
                border-radius:7px; padding:6px; selection-background-color:#235364; }
            QListWidget::item { padding:9px; }
            QListWidget::item:selected { background:#235364; color:#edfffa; border-radius:5px; }
        """)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('工作区来源  ·  '+str(current.get('profileName','未命名'))))
        layout.addWidget(QLabel('日常调整自动保存到工作区。只有「覆盖」会修改已保存的方案。'))
        self.items = QListWidget()
        layout.addWidget(self.items)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        row = QHBoxLayout()
        layout.addLayout(row)
        for name,action in [('另存为',self.create),('覆盖',self.replace),('重命名',self.rename),
                            ('删除',self.remove),('应用',self.apply),('关闭',self.reject)]:
            b = QPushButton(name)
            b.clicked.connect(lambda checked=False,fn=action:self.invoke(fn))
            row.addWidget(b)
        self.items.currentTextChanged.connect(self.details)
        self.items.itemDoubleClicked.connect(lambda _: self.invoke(self.apply))
        self.refresh(current.get('profileName',''))

    def invoke(self,fn):
        try:
            fn()
        except (OSError,ValueError,TypeError,RecursionError) as exc:
            QMessageBox.warning(self,'配置管理',str(exc))

    def refresh(self,selected=''):
        self.items.clear()
        names = sorted(p.stem for p in self.folder.glob('*.json') if p.is_file() and not p.is_symlink())
        self.items.addItems(names)
        if names:
            self.items.setCurrentRow(names.index(selected) if selected in names else 0)
        else:
            self.info.setText('点击「另存为」保存当前参数。')

    def path(self):
        return profile_path(self.folder,self.items.currentItem().text() if self.items.currentItem() else '')

    def read(self):
        data = json.loads(self.path().read_text('utf8'))
        if (not isinstance(data,dict) or not isinstance(data.get('game'),str)
                or any(type(data.get(k)) is not int for k in ('inputWidth','conf','headConf'))
                or type(data.get('headSize',90)) is not int):
            raise ValueError('配置格式不正确。')
        return dict(data,profileName=self.path().stem)

    def details(self,name):
        if name:
            try:
                d = self.read()
                w = d.get('redSize') or d['inputWidth']
                model = f'红色 YOLO11m {w} × {w}' if d.get('red640') or d.get('redSize') else f"{d['game']} · {w}"
                model=d.get('modelFile') or model
                self.info.setText(f"{model}    其他 {d['conf']}%    头部 {d['headConf']}%")
            except (OSError,ValueError,TypeError,RecursionError):
                self.info.setText('无法读取此方案。')

    def new_path(self):
        name,ok = QInputDialog.getText(self,'保存方案','方案名称')
        if ok:
            path = profile_path(self.folder,name)
            if path.exists():
                raise ValueError('方案已存在，请换一个名称。')
            return path

    def store(self,path):
        write_json(path,dict(self.current,profileName=path.stem))
        self.refresh(path.stem)

    def create(self):
        path = self.new_path()
        if path:
            self.store(path)

    def confirm(self,action):
        return (QMessageBox.question(self,'配置管理',f'确定{action}「{self.path().stem}」？',
                                     QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes)

    def replace(self):
        if self.confirm('用当前设置覆盖'):
            self.store(self.path())

    def rename(self):
        old = self.path()
        new = self.new_path()
        if new:
            old.rename(new)
            self.refresh(new.stem)

    def remove(self):
        if self.confirm('删除'):
            self.path().unlink()
            self.refresh()

    def apply(self):
        self.selected = self.read()
        self.accept()
