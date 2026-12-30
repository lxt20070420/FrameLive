"""Shared model list and per-file class editor."""
from pathlib import Path
import shutil
from PySide6.QtCore import QSignalBlocker,Qt,QModelIndex,Signal
from PySide6.QtWidgets import (QDialog,QLabel,QVBoxLayout,QHBoxLayout,
    QPushButton,QTableWidget,QTableWidgetItem,QHeaderView,QAbstractItemView,QWidget,
    QListWidget,QListWidgetItem,QFileDialog,QMessageBox)
import model_catalog as catalog
from library_files import create_file, open_folder
from model_catalog import Selection


def import_model(source):
    if source.suffix.lower() != '.onnx' or not source.is_file():
        raise ValueError('请选择单个 ONNX 模型文件。')
    target = catalog.MODELS/source.name
    existing = target.is_file() and target.samefile(source)
    if not existing:
        with source.open('rb') as stream:
            create_file(target, lambda out: shutil.copyfileobj(stream, out, 1024*1024))
    try:
        catalog.inspect_model(target, catalog.file_stamp(target))
    except Exception as exc:
        if not existing:
            target.unlink(missing_ok=True)
        raise ValueError(f'无法读取模型，请选择受支持的单文件 ONNX 模型。\n{str(exc)[:240]}') from exc
    return target.name


def model_actions(parent, select):
    row = QHBoxLayout()
    add = QPushButton('导入模型')
    folder = QPushButton('打开模型文件夹')
    row.addWidget(add)
    row.addWidget(folder)

    def choose():
        path, _ = QFileDialog.getOpenFileName(parent, '导入模型', '', 'ONNX 模型 (*.onnx *.ONNX)')
        if not path:
            return
        try:
            name = import_model(Path(path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(parent, '导入模型失败', str(exc))
            return
        select(name)

    add.clicked.connect(choose)
    folder.clicked.connect(lambda: open_folder(parent, catalog.MODELS))
    return row, add


def populate(box,files,errors,selected):
    with QSignalBlocker(box):
        box.clear()
        for key,spec in files.items():
            box.addItem(spec.title,key)
            box.setItemData(box.count()-1,spec.file+'\n'+spec.description,Qt.ToolTipRole)
        for key,reason in errors.items():
            box.addItem(f'不可用 · {key}',key)
            index=box.count()-1
            box.setItemData(index,reason,Qt.ToolTipRole)
            box.model().item(index).setEnabled(False)
        if selected not in files and selected not in errors:
            box.addItem(f'文件缺失 · {selected}' if selected else '请添加 ONNX 模型',selected)
            box.model().item(box.count()-1).setEnabled(False)
        box.setCurrentIndex(box.findData(selected))


def crop_hint(spec):
    dims=' + '.join(f'{w}×{h}' for w,h in (s.size for s in spec.parts or (spec,)))
    return f'预览 640×640  ·  模型输入 {dims}'


def summary(choice,visual=False):
    if not choice:return '请选择可用模型'
    roles=choice.roles
    targets=' → '.join(f'#{i}' for i in choice.priority)
    shown=sum(r>0 for r in roles)
    result=f'显示 {shown}/{len(roles)} 类  ·  头部 {sum(r>=2 for r in roles)} 类'
    if not visual:result+='  ·  '+('优先级 '+targets if targets else '瞄准关闭')
    return result


class PriorityList(QWidget):
    reordered=Signal()

    def __init__(self,title):
        super().__init__()
        box=QVBoxLayout(self)
        box.setContentsMargins(0,0,0,0)
        box.setSpacing(6)
        header=QHBoxLayout()
        box.addLayout(header)
        header.addWidget(QLabel(title,objectName='section'))
        header.addStretch()
        self.up=QPushButton('↑')
        self.down=QPushButton('↓')
        for button,hint,delta in ((self.up,'上移',-1),(self.down,'下移',1)):
            button.setToolTip(hint)
            button.setAccessibleName(hint)
            button.setAutoDefault(False)
            button.setFixedSize(28,26)
            button.setStyleSheet('padding:0;')
            button.clicked.connect(lambda _,d=delta:self.move_current(d))
            header.addWidget(button)
        view=self.view=QListWidget()
        view.setAccessibleName(title)
        view.setDragDropMode(QAbstractItemView.InternalMove)
        view.setDefaultDropAction(Qt.MoveAction)
        view.setDragDropOverwriteMode(False)
        view.setSelectionMode(QAbstractItemView.SingleSelection)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setSpacing(2)
        view.setStyleSheet("""
            QListWidget { background:#101923; border:1px solid #34465d; border-radius:8px;
                          padding:4px; outline:none; color:#deebf8; }
            QListWidget::item { background:#1b293a; padding:8px 5px; border-radius:5px; }
            QListWidget::item:hover { background:#27394e; }
            QListWidget::item:selected { background:#204640; color:#8af2d2; }
        """)
        view.viewport().setCursor(Qt.OpenHandCursor)
        box.addWidget(view,1)
        view.currentRowChanged.connect(self.sync_buttons)
        view.model().rowsMoved.connect(self.moved)
        self.sync_buttons()

    def sync_buttons(self):
        i=self.view.currentRow()
        self.up.setEnabled(i>0)
        self.down.setEnabled(0<=i<self.view.count()-1)

    def move_current(self,delta):
        i=self.view.currentRow()
        if i<0 or not 0<=i+delta<self.view.count():return
        self.view.model().moveRow(QModelIndex(),i,QModelIndex(),i+delta+int(delta>0))
        self.view.setCurrentRow(i+delta)

    def order(self):
        return tuple(self.view.item(i).data(Qt.UserRole) for i in range(self.view.count()))

    def set_entries(self,entries):
        view=self.view
        old=view.currentItem()
        selected=old.data(Qt.UserRole) if old else None
        view.clear()
        for key,label in entries:
            item=QListWidgetItem()
            item.setData(Qt.UserRole,key)
            item.setToolTip(label)
            item.setFlags(item.flags() & ~Qt.ItemIsDropEnabled)
            view.addItem(item)
            if selected==key:view.setCurrentItem(item)
        if view.count() and view.currentRow()<0:view.setCurrentRow(0)
        self.renumber()

    def renumber(self):
        for i in range(self.view.count()):
            item=self.view.item(i)
            item.setText(f'≡   {i+1}    {item.toolTip()}')
        self.sync_buttons()

    def moved(self):
        self.renumber()
        self.reordered.emit()


class Classes(QDialog):
    def __init__(self,parent,choice,visual=False):
        super().__init__(parent)
        self.spec=choice.spec
        self.visual=visual
        self.setWindowTitle('模型类别' if visual else '类别与瞄准')
        self.setMinimumWidth(520 if visual else 720)
        self.resize(520 if visual else 820,max(420,min(610,265+len(choice.roles)*36)))
        self.setStyleSheet("""
        QTableWidget { border:1px solid #34465d; border-radius:7px; background:#101923;
                       color:#e3edf7; alternate-background-color:#172330; }
        QHeaderView::section { color:#a9bdcf; background:#223144; padding:7px; border:0; }
        QPushButton#role { padding:0; background:#111b29; border:1px solid #788ea5; border-radius:5px;
                            font-size:15px; font-weight:bold; color:#0a2223; }
        QPushButton#role:disabled { background:#1d2937; border-color:#36475b; }
        QPushButton#role:checked { background:#68dfbc; border-color:#68dfbc; }
        QPushButton#role:hover { border:2px solid #bcf6e8; }
        """)
        outer=QVBoxLayout(self)
        outer.setSpacing(10)
        outer.setContentsMargins(16,16,16,16)
        title=QLabel(self.spec.title)
        title.setTextFormat(Qt.PlainText)
        title.setWordWrap(True)
        title.setStyleSheet('font-size:16px; font-weight:bold')
        outer.addWidget(title)
        outer.addWidget(QLabel(crop_hint(self.spec)))
        help_text=('标为头部的类别显示红框，其他类别显示蓝框。' if visual else
                   '先勾选「头部」，再选择「瞄准」。只勾选头部时显示红框，不输出该类坐标。')
        help_label=QLabel(help_text)
        help_label.setWordWrap(True)
        outer.addWidget(help_label)
        headers=['编号','模型原始类别','显示','头部']+([] if visual else ['瞄准'])
        t=self.table=QTableWidget(len(choice.roles),len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setSelectionMode(QAbstractItemView.NoSelection)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setShowGrid(False)
        t.setAlternatingRowColors(True)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(36)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Fixed)
        t.horizontalHeader().setSectionResizeMode(1,QHeaderView.Stretch)
        for i in range(len(headers)):
            if i!=1:t.setColumnWidth(i,68)
        self.rows=[]
        for i,(name,role) in enumerate(zip(self.spec.names,choice.roles,strict=True)):
            number=QTableWidgetItem(str(i))
            number.setTextAlignment(Qt.AlignCenter)
            t.setItem(i,0,number)
            item=QTableWidgetItem(name)
            item.setToolTip(name)
            t.setItem(i,1,item)
            row=[]
            for j in range(2,len(headers)):
                cell=QWidget()
                layout=QHBoxLayout(cell)
                layout.setContentsMargins(0,0,0,0)
                cb=QPushButton(objectName='role')
                cb.setCheckable(True)
                cb.setFixedSize(23,23)
                cb.setCursor(Qt.PointingHandCursor)
                cb.setAutoDefault(False)
                cb.setToolTip(f'{headers[j]}  ·  #{i} {name}')
                cb.setAccessibleName(f'{i} {name} {headers[j]}')
                cb.setChecked(role>=j-1)
                layout.addWidget(cb,0,Qt.AlignCenter)
                t.setCellWidget(i,j,cell)
                row.append(cb)
            self.rows.append(row)
        content=QHBoxLayout()
        content.setSpacing(14)
        outer.addLayout(content,1)
        content.addWidget(t,1)
        self.priority=None
        if not visual:
            side=QVBoxLayout()
            side.setSpacing(6)
            content.addLayout(side)
            self.priority=PriorityList('瞄准优先级')
            self.priority.setFixedWidth(220)
            side.addWidget(self.priority,1)
            self.order_hint=QLabel()
            self.order_hint.setFixedWidth(220)
            self.order_hint.setWordWrap(True)
            self.order_hint.setStyleSheet('color:#a9bdd3;font-size:13px;')
            side.addWidget(self.order_hint)
            self.priority.reordered.connect(self.update_choice)
        self.status=QLabel()
        self.status.setStyleSheet('color:#73dec6;')
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        footer=QHBoxLayout()
        outer.addLayout(footer)
        if not visual:
            clear=QPushButton('关闭全部瞄准')
            clear.clicked.connect(self.clear_targets)
            footer.addWidget(clear)
        footer.addStretch()
        cancel=QPushButton('取消')
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.apply=QPushButton('应用到此模型')
        self.apply.setStyleSheet('background:#63dfbd; color:#0b1c23; font-weight:bold; padding:9px 16px;')
        self.apply.clicked.connect(self.accept)
        footer.addWidget(self.apply)
        self.result_choice=choice
        for i,row in enumerate(self.rows):
            for cb in row:cb.toggled.connect(lambda _,r=i:self.changed(r))
            self.update_row(i)
        self.refresh_order()

    def clear_targets(self):
        for i,row in enumerate(self.rows):
            with QSignalBlocker(row[2]):row[2].setChecked(False)
            self.update_row(i)
        self.refresh_order()

    def update_row(self,i):
        row=self.rows[i]
        for j,cb in enumerate(row[1:],1):
            allowed=row[j-1].isChecked()
            if not allowed:
                with QSignalBlocker(cb):cb.setChecked(False)
            cb.setEnabled(allowed)
        for cb in row:cb.setText('✓' if cb.isChecked() else '')

    def changed(self,i):
        self.update_row(i)
        self.refresh_order()

    def refresh_order(self):
        roles=tuple(sum(cb.isChecked() for cb in r) for r in self.rows)
        self.result_choice=Selection(self.spec,roles,self.result_choice.priority)
        if self.priority is not None:
            order=self.result_choice.priority
            self.priority.set_entries((k,f'#{k}  {self.spec.names[k]}') for k in order)
            self.order_hint.setText('拖动排序，越靠上越优先。只比较范围内的目标。' if len(order)>1 else
                                    '再勾选一个瞄准类别即可排序。' if order else '勾选「瞄准」后，类别会出现在这里。')
        self.update_choice()

    def update_choice(self):
        choice=self.result_choice
        if self.priority is not None and self.priority.order()!=choice.priority:
            self.result_choice=Selection(self.spec,choice.roles,self.priority.order())
        self.apply.setEnabled(any(choice.roles))
        self.status.setText(summary(self.result_choice,self.visual) if any(choice.roles) else '请至少保留一个显示类别。')
