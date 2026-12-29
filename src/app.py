"""FrameLive desktop application. The GUI owns configuration and session lifetime."""
import json
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QSignalBlocker, QEvent, QBuffer, QIODevice, QSaveFile, QUrl
from PySide6.QtGui import QImage, QKeySequence, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QPushButton, QTabWidget, QVBoxLayout, QWidget, QSizePolicy,
    QDialog, QGridLayout, QMessageBox
)

from panel_widgets import (Parameter, Trend, ResponseChart, Readout, LatencyChart,
                           scroll_page, Combo, MINT, BLUE, AMBER)
import realtime
import model_catalog as catalog
import model_panel
from profiles import Profiles
import runtime as rt
import secondary
import tracking
from preview import Preview, icon
from recording import Recording
from serial_check import SerialCheck
import maintenance
from update_panel import Updates

IS_MAC=realtime.IS_MAC
if IS_MAC:
    import mac_ui
    from mac_desktop import virtual_key

DEVICE,PORT,WINDOW=('macDevice','macPort','macWindow') if IS_MAC else ('device','port','window')
FILE=catalog.ROOT/'settings.json'
RECORDINGS=FILE.parent/'recordings'

def model_key(state):
    choice=state.get('selection')
    return choice.spec.file if choice else None


STYLES="""
QWidget { color:#e4edf7; font:14px 'Microsoft YaHei UI'; }
QLabel#brand { font:700 23px 'Segoe UI'; color:#f8fbff; }
QLabel#title { font-size:15px; font-weight:600; }
QLabel#value {font:600 23px 'Segoe UI';color:#eef6ff;}
QLabel#saved {color:#73dec6; font-size:13px;}
QPushButton, QComboBox { background:#253244; border:1px solid #344356; border-radius:7px; padding:8px 11px; }
QPushButton:hover, QComboBox:hover { background:#304259; border-color:#567089; }
QPushButton:pressed { background:#354c5f; }
QPushButton:disabled,QComboBox:disabled,QCheckBox:disabled { color:#728197; }
QPushButton#run {background:#57dfbf; color:#0c2524; font-weight:700; font-size:16px; border:none; padding:13px; }
QPushButton#run:hover {background:#7deace;}
QPushButton#run:disabled {background:#2f4949;color:#9ab8b6;}
QPushButton#stop {background:#ff798a; color:#261217; font-weight:700; font-size:16px; border:none; padding:13px;}
QComboBox { background:#101822; padding:7px 22px 7px 11px; }
QComboBox::drop-down {border:none;width:24px;}
QComboBox::down-arrow {image:none;}
QComboBox QAbstractItemView {background:#1b2839;selection-background-color:#31545b;selection-color:white;outline:0;}
QTabWidget::pane { border:0; background:transparent; }
QTabBar::tab {color:#a6b8cd;border-bottom:2px solid #2b3849;padding:8px 13px;font-weight:600;}
QSlider::groove:horizontal {height:5px;background:#37475c;border-radius:2px;}
QSlider::sub-page:horizontal {background:#50d4b7;border-radius:2px;}
QSlider::handle:horizontal {width:14px; margin:-5px 0; border-radius:7px; background:#e1fff7;}
QCheckBox {spacing:9px;padding:3px 0;}
QToolTip {background:#1d2939;color:#edf7ff;border:1px solid #364658;padding:5px;}
QMessageBox,QFileDialog,QDialog {background:#19222f;}

QWidget#root {background:#0e151f;}
QFrame#tile,QFrame#right {background:#182230;border:1px solid #29384a;border-radius:12px;}
QFrame#readout {background:#101a27;border:1px solid #27384d;border-radius:9px;}
QLabel#section {font-size:14px;font-weight:600;color:#77e0cb;}
QLabel#data {font-size:13px;color:#e6eef9;font-weight:500;}
QLabel#small {color:#a1b4c9;font-size:13px;}
QLabel#pill {background:#193c3b;color:#7de9cd;border-radius:10px;padding:5px 12px;}
QTabBar::tab:hover {color:#eef6ff;background:#243145;}
QTabBar::tab:selected {color:#6ae2c5;border-bottom:2px solid #57dfbf;}
QScrollArea, QScrollArea > QWidget > QWidget {background:transparent;border:0;}
QScrollBar:vertical {background:transparent;width:7px;margin:2px 0;}
QScrollBar::handle:vertical {background:#485d76;border-radius:3px;min-height:28px;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent;}
QDoubleSpinBox {color:#88e5d2;background:#0e1925;padding:1px 0;border:1px solid #35485e;border-radius:5px;}
QDoubleSpinBox:focus,QComboBox:focus {border:1px solid #53ddc2;}
QDoubleSpinBox:disabled,QLabel:disabled {color:#8192a7;}
QSlider::sub-page:horizontal:disabled {background:#495c71;}
QSlider::handle:horizontal:disabled {background:#77899e;}
QPushButton#flat {font-size:13px;padding:3px 6px;background:transparent;color:#89bcfa;border:0;}
QPushButton#flat:hover {background:#263d56;color:#b2dbff;}
QPushButton#flat:disabled {color:#718096;}
QPushButton#smallButton {padding:7px 9px;font-size:13px;}
QPushButton:disabled {background:#202b3b;color:#7f91a7;}

"""

def label(text='',style='',wrap=False):
    w=QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(style)
    w.setWordWrap(wrap)
    if wrap:w.setMinimumWidth(1)
    return w

def button(text,action):
    w=QPushButton(text)
    w.clicked.connect(action)
    w.setCursor(Qt.PointingHandCursor)
    return w

def row(layout,*widgets):
    r=QHBoxLayout()
    r.setSpacing(9)
    for w in widgets:
        if w is None:r.addStretch()
        else:r.addWidget(w)
    layout.addLayout(r)
    return r

def combo(entries=(),value=None):
    c=Combo()
    c.setMinimumWidth(30)
    c.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
    c.setMaxVisibleItems(12)
    for name,data in entries:c.addItem(name,data)
    i=c.findData(value)
    if i>=0:c.setCurrentIndex(i)
    return c

def number(value,default,lo,hi):
    return min(hi,max(lo,value)) if type(value) is int else default

def read_config():
    if FILE.is_file():
        try:
            data=json.loads(FILE.read_text('utf8'))
            if isinstance(data,dict):return data
        except (ValueError,OSError,RecursionError):pass
    return {}

class Panel(QWidget):
    def __init__(self,config=None):
        super().__init__()
        self.setObjectName('root')
        self.setWindowTitle('FrameLive  ·  视频识别')
        self.setWindowIcon(icon())
        self.setAcceptDrops(True)
        self.cfg=read_config() if config is None else config
        self.cfg.setdefault('profileName','win瓦罗兰特')
        self.tuning=tracking.settings(self.cfg.get('tracking'))
        self.binding=False
        self.closing=False
        self.was_live=False
        self.last_key=False
        self.version=0
        self.raw=False
        self.save_timer=QTimer(self,singleShot=True,interval=180)
        self.save_timer.timeout.connect(self.save)
        self.library,self.model_errors=catalog.scan()
        self.restore()
        self.last_metrics={}
        self.build()
        styles=STYLES
        if IS_MAC:
            styles=styles.replace('Microsoft YaHei UI','PingFang SC').replace('Segoe UI','Helvetica Neue')
        self.setStyleSheet(styles)
        self.setMinimumSize(920,630)
        screen=QApplication.primaryScreen().availableGeometry()
        self.resize(min(screen.width()-36,number(self.cfg.get('width'),1176,920,5000)),
                    min(screen.height()-55,number(self.cfg.get('height'),748,630,3000)))
        self.refresh()
        self.scan_ports()
        self.update_controls()
        self.configure()
        self.pages.setCurrentIndex(1)
        self.poll=QTimer(self,interval=130)
        self.poll.timeout.connect(self.sync)
        self.poll.start()
        self.pulse=QTimer(self,interval=8)
        self.pulse.setTimerType(Qt.PreciseTimer)
        self.pulse.timeout.connect(self.tick)
        self.pulse.start()
        self.view_timer=QTimer(self,interval=16)
        self.view_timer.timeout.connect(self.view.sync)
        self.view_timer.start()
        QApplication.instance().installEventFilter(self)

    def restore(self):
        cfg=self.cfg
        state=rt.state
        self.requested_file=catalog.configured_file(cfg)
        spec=self.library.get(self.requested_file)
        if spec:
            state.update(catalog.selection(spec,cfg).fields())
        else:
            state.update(selection=None,hasHeads=False,hasTargets=False,redSize=0)
        for k,lo,hi in [('conf',5,95),('headConf',5,95),('headSize',60,100),('ms',300,5000),('aimRadius',10,540)]:
            state[k]=number(cfg.get(k),state[k],lo,hi)
        state['offset']=tuple(number(cfg.get(k),0,-80,80) for k in ('dx','dy'))
        key=cfg.get('key')
        if (isinstance(key,dict) and number(key.get('code'),0,0,255) not in (0,27,123)
                and isinstance(key.get('name'),str) and 0<len(key['name'])<=24):
            state['track']['key']=key
        state['track']['enabled']=cfg.get('marks') is True

    def build(self):
        outer=QVBoxLayout(self)
        outer.setContentsMargins(17,13,17,12)
        outer.setSpacing(11)
        logo=label()
        logo.setPixmap(self.windowIcon().pixmap(35,35))
        self.saved=label('配置已保存','saved')
        self.indicator=label('初始化','pill')
        self.profiles=button('配置管理',self.manage_profiles)
        self.profiles.setToolTip('工作区来源 · '+str(self.cfg['profileName']))
        self.test_port=button('串口测试',self.open_serial_check)
        self.updates=button('更新与环境',self.open_updates)
        row(outer,logo,label('FrameLive','brand'),label('   /   视频识别','small'),None,self.profiles,self.test_port,self.updates,self.saved,self.indicator)
        body=QHBoxLayout()
        body.setSpacing(13)
        outer.addLayout(body,1)
        left=QVBoxLayout()
        left.setSpacing(10)
        body.addLayout(left,1)
        stats=QHBoxLayout()
        left.addLayout(stats)
        self.values=[]
        self.trends=[]
        for title,unit in [('采集帧率','FPS'),('识别帧率','FPS'),('模型执行','ms'),('接帧到出框','ms')]:
            tile=QFrame(objectName='tile')
            v=QVBoxLayout(tile)
            v.setContentsMargins(12,8,12,6)
            v.setSpacing(2)
            desc=label(title,'small')
            tile.setToolTip('最近两秒的中位数' if unit=='ms' else '最近两秒的实测帧率')
            v.addWidget(desc)
            value=label('—','value')
            row(v,value,label(unit,'small'),None)
            self.values.append(value)
            trend=Trend((BLUE,MINT,'#bba5ff',AMBER)[len(self.trends)])
            v.addWidget(trend)
            self.trends.append(trend)
            stats.addWidget(tile,1)
        block=QFrame(objectName='tile')
        left.addWidget(block,1)
        inner=QVBoxLayout(block)
        inner.setContentsMargins(12,4,12,6)
        self.setup_pages(inner)
        self.info=label('正在加载检测模型…','small',True)
        self.info.setFixedHeight(24)
        inner.addWidget(self.info)
        self.open_file=button('打开图片',self.open_image)
        self.shot=button('延时截图 · 5 秒',self.delay)
        self.toggle=button('查看原图',self.toggle_image)
        self.export=button('保存标注图',self.export_image)
        for w in (self.open_file,self.shot,self.toggle,self.export):w.setObjectName('smallButton')
        row(left,self.open_file,self.shot,None,self.toggle,self.export)
        self.side=QFrame(objectName='right')
        self.side.setFixedWidth(378)
        body.addWidget(self.side)
        right=QVBoxLayout(self.side)
        right.setContentsMargins(14,8,14,14)
        right.setSpacing(7)
        self.tabs=QTabWidget()
        right.addWidget(self.tabs,1)
        self.source_tab(self.tab('视频源'))
        self.detect_tab(self.tab('检测'))
        self.follow_tab(self.tab('跟随'))
        self.output_tab(self.tab('输出'))
        self.summary=label('','small',True)
        self.summary.setFixedHeight(42)
        self.summary.setAlignment(Qt.AlignVCenter|Qt.AlignLeft)
        right.addWidget(self.summary)
        self.run=button('开始识别',self.start_stop)
        self.run.setObjectName('run')
        self.run.setEnabled(False)
        right.addWidget(self.run)
        self.paste_key='⌘ + V' if IS_MAC else 'Ctrl + V'
        self.footer=label(f'F12  截图或停止识别     ·     {self.paste_key}  粘贴图片','small')
        outer.addWidget(self.footer)

    def setup_pages(self,inner):
        self.pages=QTabWidget()
        inner.addWidget(self.pages,1)
        screen=QWidget()
        self.pages.addTab(screen,'画面预览')
        layout=QVBoxLayout(screen)
        layout.setContentsMargins(0,8,0,0)
        layout.setSpacing(6)
        self.res=label('视频预览','small')
        self.legend=label('■身体','small')
        self.legend.setStyleSheet('color:#52dbed')
        self.head_legend=label('■头部','small')
        self.head_legend.setStyleSheet('color:#ff8191')
        self.item_legend=label('■道具','small')
        self.item_legend.setStyleSheet('color:#ffc857')
        self.saved_until=0
        self.record_btn=button('开始录制',self.toggle_recording)
        self.record_btn.setEnabled(False)
        self.record_btn.setToolTip('开始识别并出现实时画面后，可录制带标注的预览视频')
        self.folder_btn=button('打开目录',self.open_recordings)
        self.folder_btn.setToolTip(str(RECORDINGS))
        self.folder_btn.setEnabled(RECORDINGS.is_dir())
        self.record_btn.setObjectName('smallButton')
        self.folder_btn.setObjectName('flat')
        row(layout,self.res,None,self.legend,self.head_legend,self.item_legend,self.record_btn,self.folder_btn)
        self.view=Preview()
        layout.addWidget(self.view,1)
        overview,box=scroll_page()
        self.pages.addTab(overview,'参数总览')
        grid=QGridLayout()
        grid.setSpacing(9)
        box.addLayout(grid)
        self.cards=[]
        for i,(title,keys) in enumerate([
                ('视频源',['检测模型','模型输入','推理引擎','预处理','画面来源','设备 / 窗口','采集请求','识别区域']),
                ('检测',['置信度','头部阈值','头框大小','水平微调','垂直微调','截图标记','识别类别','偏移应用']),
                ('跟随',['速度','水平换算','垂直换算','定位力度','变速距离','锁定防抖','反馈延迟','预测时间','预测上限','过程噪声 Q','水平运动补偿']),
                ('输出',['输出模式','位移参照','跟随方式','已存热键','自动扳机','范围半径','本机 UDP','回放标记','串口','波特率'])]):
            card=Readout(title,keys,lambda checked=False,n=i:self.tabs.setCurrentIndex(n))
            self.cards.append(card)
            grid.addWidget(card,i//2,i%2)
        grid.setColumnStretch(0,1)
        grid.setColumnStretch(1,1)
        box.addWidget(label('总览保留未启用的参数值。点击“调整”可查看生效条件。','small',True))
        box.addStretch()
        monitor,box=scroll_page()
        self.pages.addTab(monitor,'运行监测')
        row(box,label('处理耗时','section'),None,label('最近 2 秒  ·  中位数与第 95 百分位','small'))
        self.latency_chart=LatencyChart()
        box.addWidget(self.latency_chart)
        self.capture_card=Readout('视频流',['实际输入','像素格式','图像处理','帧覆盖率','请求帧率'])
        self.motion_card=Readout('跟随状态',['中心偏移','锁定防抖','横向预测','估计反馈','横向修正系数','前馈补偿','换向制动','输出次数'])
        cards=row(box,self.capture_card,self.motion_card)
        for i in (0,1):cards.setStretch(i,1)
        box.addWidget(label('帧覆盖率表示识别开始前被新帧替换的比例。耗时不含采集卡内部缓冲。','small',True))
        box.addStretch()
        self.pages.currentChanged.connect(self.refresh_pages)

    def refresh_pages(self):
        # Sample existing state on the UI timer. No additional capture or inference.
        page=self.pages.currentIndex()
        if not page:return
        s=rt.state
        obj=rt.stream
        if page==2:
            metrics=self.last_metrics if obj else {}
            self.latency_chart.refresh(metrics)
            item=obj.preview if obj else None
            link=obj.link if obj else None
            self.capture_card.fill([
                f'{item[2]} × {item[3]}' if item else '—',
                ((obj.pixel_format if obj.card else '录像' if obj.video else '窗口') or '—') if obj else '—',
                (obj.processing or '—') if obj else '—',
                f"{metrics['overwrite']}%" if 'overwrite' in metrics else '—',
                self.rate.currentText() if self.source.currentData()=='card' else '—'])
            visible=item[4] if item and link and link.visible and time.perf_counter()-item[-1]<=realtime.MAX_FRAME_AGE else None
            offset=hold=lead=delay=ratio=stride=braking='—'
            if visible and visible[1]==obj.gesture:
                x,y=visible[2]
                offset=f'{x-item[2]//2:+d}, {y-item[3]//2:+d} px'
                if link.motion.reference=='centre':
                    ctrl=link.motion.controller
                    hold=(f'已稳定 · {ctrl.hold_radius:g} px' if ctrl.settled else
                          '未稳定' if ctrl.params['holdPx'] else '关闭')
                    lead=f'{ctrl.lead:+.1f} px'
                    if ctrl.feedback:
                        delay=f'{ctrl.delay*1000:.1f} ms'
                        ratio=f'{ctrl.pan_ratio:.2f} ×'
                        stride=f'{ctrl.stride:+.2f} px'
                        braking='触发' if ctrl.braking else '未触发'
            self.motion_card.fill([offset,hold,lead,delay,ratio,stride,braking,link.moves if link else '—'])
            return
        card=self.source.currentData()=='card'
        supported=s['hasTargets']
        mode=self.mode.currentData() if supported else 'off'
        using=mode!='off'
        auto=using and self.automatic.isChecked()
        key=self.hotkey.currentText() if using and self.hotkey.currentData() else s['track']['key']['name']
        fmt=self.format.currentText()+' · '+self.rate.currentText()
        self.cards[0].fill([self.model.currentText(),s['resolution'] if s['ready'] else '—',
            ' · '.join(filter(None,(s.get('backend'),s['precision']))) or '—',
            self.preprocess.currentText().split('·')[-1].strip() if s.get('cuda_available') else 'CPU / OpenCV',self.source.currentText(),
            self.target.currentText(),fmt if card else '窗口尺寸',
            '固定中心 640×640'])
        self.cards[1].fill([self.controls[k].field.text() for k in ('conf','headConf','headSize','dx','dy','ms')]+[
            model_panel.summary(s.get('selection')),
            '不启用' if card else '窗口悬浮层'])
        self.cards[2].fill([f'{self.speed.currentData()}%']+[self.fields[k].field.text() for k in tracking.LIMITS]+
                           ['开启' if self.compensation.isChecked() else '关闭'])
        self.cards[3].fill([self.mode.currentText() if supported else '仅画面识别',
            ('固定画面中心' if card and self.reference.currentData()=='centre' else '上一帧目标') if using else '—',
            '自动' if auto else '按住热键' if using or (supported and self.marks.isChecked()) else '—',
            key,('按住 · 单击' if mode=='serial' else '按住 · 仅模拟') if self.trigger_active() else '关闭',
            self.radius_row.field.text(),'47831' if supported and self.udp.isChecked() else '关闭',
            '开启' if supported and not using and self.marks.isChecked() else '关闭',
            self.port.currentData() or '未选择',self.baud.currentData()])

    def tab(self,title):
        scroll,v=scroll_page()
        self.tabs.addTab(scroll,title)
        return v

    def flat(self,text,action):
        w=button(text,action)
        w.setObjectName('flat')
        return w

    def source_tab(self,v):
        v.setSpacing(6)
        self.rescan=button('刷新目录',self.refresh_models)
        self.class_button=button('类别与瞄准',self.choose_classes)
        row(v,label('检测模型','section'),None,self.rescan,self.class_button)
        self.model=combo()
        model_panel.populate(self.model,self.library,self.model_errors,self.requested_file)
        v.addWidget(self.model)
        self.model.currentIndexChanged.connect(self.switch_model)
        self.fixed_hint=label('','saved',True)
        self.fixed_hint.setToolTip('预览固定取中心 640×640 原图。仅模型输入按需缩放，非正方形输入等比补灰边。')
        v.addWidget(self.fixed_hint)
        self.classes_text=label('','small',True)
        v.addWidget(self.classes_text)
        self.engine=label('加载中…','small',True)
        v.addWidget(self.engine)
        self.preprocess=combo([('预处理  ·  自动优化','auto'),('预处理  ·  GPU / CUDA','cuda'),
                               ('预处理  ·  CPU / OpenCV','cpu')],self.cfg.get('preprocess','auto'))
        self.preprocess.currentIndexChanged.connect(self.configure)
        v.addWidget(self.preprocess)
        self.cpu_hint=label('预处理  ·  CPU / OpenCV','small',True)
        v.addWidget(self.cpu_hint)
        v.addWidget(label('画面来源','section'))
        sources=[('窗口捕获','window'),('采集卡直连','card')]
        if IS_MAC:sources.append(('本地录像','video'))
        self.source=combo(sources,self.cfg.get('source'))
        v.addWidget(self.source)
        self.source.currentIndexChanged.connect(self.change_source)
        self.source_title=label('捕获窗口')
        self.refresh_btn=button('刷新窗口',self.refresh_source)
        row(v,self.source_title,None,self.refresh_btn)
        self.target=combo()
        self.target.currentIndexChanged.connect(self.select_target)
        v.addWidget(self.target)
        self.format=combo([('设备默认分辨率','auto'),('1920 × 1080','1920x1080'),
                           ('1280 × 720','1280x720'),('2560 × 1440','2560x1440'),
                           ('3840 × 2160','3840x2160')],self.cfg.get('format'))
        self.rate=combo([('默认帧率',0)]+[(f'{n} FPS',n) for n in (30,60,120,144,165,180,200,240)],self.cfg.get('rate'))
        self.format.currentIndexChanged.connect(self.configure)
        self.rate.currentIndexChanged.connect(self.configure)
        formats=row(v,self.format,self.rate)
        formats.setStretch(0,3)
        formats.setStretch(1,2)
        self.capture_format=combo([('采集格式  ·  自动','auto'),('采集格式  ·  MJPEG','MJPG'),
                                   ('采集格式  ·  NV12','NV12')],self.cfg.get('captureFormat'))
        if IS_MAC:mac_ui.restore_formats(self)
        else:self.capture_format.setToolTip('自动模式在请求超过 120 FPS 时优先使用 MJPEG。实际帧率请看「采集帧率」。')
        self.capture_format.currentIndexChanged.connect(self.configure)
        v.addWidget(self.capture_format)
        self.tip=label('','small',True)
        v.addWidget(self.tip)
        if IS_MAC:
            self.measure=button('三模型离线测速',lambda:mac_ui.measure(self))
            v.addWidget(self.measure)
        v.addStretch()


    def detect_tab(self,v):
        self.sliders={}
        self.controls={}
        v.setSpacing(8)
        row(v,label('识别阈值','section'),None,self.flat('恢复默认',self.reset_detection))
        for key,title,limits,value,unit,tip in [
                ('conf','身体置信度',(35,5,95,1),rt.state['conf'],'%','低于阈值的框会被过滤。'),
                ('headConf','头部置信度',(35,5,95,1),rt.state['headConf'],'%','仅适用于有头部标签的模型。'),
                ('headSize','头框大小',(90,60,100,1),rt.state['headSize'],'%','围绕中心缩放头框，中心位置不变。'),
                ('dx','水平偏移',(0,-80,80,1),rt.state['offset'][0],' px','正值向右，只影响窗口悬浮层。'),
                ('dy','垂直偏移',(0,-80,80,1),rt.state['offset'][1],' px','正值向下，只影响窗口悬浮层。'),
                ('ms','标记时长',(3000,300,5000,100),rt.state['ms'],' ms','主屏截图后的悬浮框显示时长。')]:
            if key=='dx':
                self.detect_hint=label('','small',True)
                v.addWidget(self.detect_hint)
                v.addSpacing(5)
                row(v,label('窗口悬浮层','section'),None,self.flat('偏移归零',self.reset_offset))
            if key=='ms':
                self.offset_hint=label('','small',True)
                v.addWidget(self.offset_hint)
                v.addSpacing(5)
                v.addWidget(label('截图标记','section'))
            control=Parameter(title,limits,value,unit,tip)
            control.changed.connect(self.configure)
            self.controls[key]=control
            self.sliders[key]=control.slider
            v.addWidget(control)
        self.conf_caption=self.controls['conf'].caption
        v.addStretch()

    def reset_detection(self):
        for k in ('conf','headConf','headSize'):
            if self.controls[k].isEnabled():self.controls[k].reset()

    def reset_offset(self):
        for key in ('dx','dy'):self.controls[key].reset()

    def follow_tab(self,v):
        v.setSpacing(5)
        self.follow_hint=label('','small',True)
        v.addWidget(self.follow_hint)
        self.follow_fields=QWidget()
        v.addWidget(self.follow_fields)
        group=QVBoxLayout(self.follow_fields)
        group.setContentsMargins(0,0,0,0)
        group.setSpacing(4)
        self.speed=combo([(f'跟随速度  ·  {s}%',s) for s in secondary.SPEEDS],
                         self.cfg.get('followSpeed',secondary.DEFAULT_SPEED))
        self.speed.currentIndexChanged.connect(self.configure)
        row(group,self.speed,self.flat('恢复默认',self.reset_follow)).setStretch(0,1)
        self.compensation=QCheckBox('水平运动补偿')
        self.compensation.setToolTip('利用两侧背景估计真实横移，连续左右修正时降低力度。过程噪声 Q 控制平滑窗口。')
        self.compensation.setChecked(self.tuning.get('motionCompensation',False))
        self.compensation.toggled.connect(self.configure)
        group.addWidget(self.compensation)
        self.fields={}
        for key,title,unit,tip in [
                ('scaleX','水平换算','', '每像素对应的横向计数。'),
                ('scaleY','垂直换算','', '每像素对应的纵向计数。'),
                ('strength','定位力度','', '控制基础位置修正的比例。'),
                ('rampPx','变速距离',' px','进入这个距离后逐渐减速。'),
                ('holdPx','锁定防抖',' px','稳定后忽略小幅偏差，超出范围逐渐恢复力度。小框自动缩小范围。设为 0 恢复原跟随方式。'),
                ('feedbackMs','反馈延迟',' ms','串口输出到画面反映位移的估计时间。'),
                ('leadMs','预测时间',' ms','设为 0 可关闭横向提前量。'),
                ('maxLead','预测上限',' px','提前量还受当前目标框宽度限制。'),
                ('noiseQ','过程噪声 Q','','数值较低时更平滑，方向变化时响应较慢。')]:
            if key=='scaleX':group.addWidget(label('定位  ·  换算单位为计数 / 像素','section'))
            if key=='leadMs':group.addWidget(label('横向预测','section'))
            field=Parameter(title,tracking.LIMITS[key],self.tuning[key],unit,tip)
            field.changed.connect(self.configure)
            group.addWidget(field)
            self.fields[key]=field
        self.curve=ResponseChart()
        v.addWidget(self.curve)
        v.addStretch()

    def reset_follow(self):
        self.compensation.setChecked(False)
        self.speed.setCurrentIndex(self.speed.findData(secondary.DEFAULT_SPEED))
        for field in self.fields.values():field.reset()

    def output_tab(self,v):
        v.setSpacing(5)
        self.output_hint=label('','small',True)
        v.addWidget(self.output_hint)
        self.output_fields=QWidget()
        v.addWidget(self.output_fields)
        v.addStretch()
        v=QVBoxLayout(self.output_fields)
        v.setContentsMargins(0,0,0,0)
        v.setSpacing(8)
        v.addWidget(label('副机输出','section'))
        self.mode=combo([('黄色指针模拟','preview'),('仅检测 / UDP','off'),('MAKCU 串口','serial')],
                        self.cfg.get('mode','preview'))
        v.addWidget(self.mode)
        self.reference=combo([('位移参照  ·  固定画面中心','centre'),
                              ('位移参照  ·  上一帧目标','previous')],self.cfg.get('cardReference','centre'))
        self.reference.currentIndexChanged.connect(self.mode_changed)
        v.addWidget(self.reference)
        self.udp=QCheckBox('发送瞄准点坐标 · UDP 47831')
        self.udp.setChecked(self.cfg.get('udp',True) is True)
        self.udp.toggled.connect(self.configure)
        v.addWidget(self.udp)
        self.marks=QCheckBox('按住热键标记可见瞄准点')
        self.marks.setChecked(rt.state['track']['enabled'])
        self.marks.toggled.connect(self.configure)
        v.addWidget(self.marks)
        self.key_button=button(rt.state['track']['key']['name'],self.bind)
        self.hotkey=combo([('副机键鼠','')]+[(f'主机鼠标 · {title}',name)
                          for name,title in secondary.BUTTONS.items()]+
                          [(f'MAKCU · {secondary.HOST_KEYS[name]}',name) for name in secondary.CTRL_KEYS],
                          self.cfg.get('hostButton',''))
        self.hotkey.currentIndexChanged.connect(self.mode_changed)
        self.automatic=QCheckBox('自动吸附')
        self.automatic.setToolTip('开启后无需按键即可跟随。自动扳机始终需要按住热键。')
        self.automatic.setChecked(self.cfg.get('automatic') is True)
        self.automatic.toggled.connect(self.mode_changed)
        self.trigger=QCheckBox('自动扳机 · 按住单击')
        self.trigger.setChecked(self.cfg.get('holdTrigger') is True)
        self.trigger.setToolTip('仅采集卡固定中心模式。按住指定键，准星进入当前头框时单击，原目标消失后再触发。')
        self.trigger.toggled.connect(self.mode_changed)
        row(v,self.automatic,None,self.trigger)
        self.key_title=label('热键','small')
        row(v,self.key_title,self.hotkey,self.key_button).setStretch(1,1)
        self.radius_row=Parameter('瞄准半径',(secondary.DEFAULT_RADIUS,10,540,1),rt.state['aimRadius'],' px',
                                  '圆心为画面中心。原画面像素，识别时可调。')
        self.sliders['aimRadius']=self.radius_row.slider
        self.radius_row.changed.connect(self.configure)
        v.addWidget(self.radius_row)
        self.port_title=label('设备串口','section')
        self.scan=button('刷新串口',self.scan_ports)
        row(v,self.port_title,None,self.scan)
        self.port=combo()
        self.port.currentIndexChanged.connect(self.select_port)
        v.addWidget(self.port)
        self.baud=combo([('115200 波特',115200),('4000000 波特',4000000)],self.cfg.get('baud'))
        self.baud.currentIndexChanged.connect(self.configure)
        v.addWidget(self.baud)
        self.output_help=label('','small',True)
        v.addWidget(self.output_help)
        v.addStretch()
        self.mode.currentIndexChanged.connect(self.mode_changed)

    def trigger_supported(self):
        choice=rt.state.get('selection')
        return bool(choice and rt.state['game']=='valorant' and rt.state['hasTargets']
                    and any(r.aim and r.category==catalog.HEAD for r in choice.rules))

    def trigger_active(self):
        return (self.trigger.isChecked() and self.trigger_supported()
                and self.mode.currentData()!='off' and self.source.currentData()=='card'
                and self.reference.currentData()=='centre')

    def mode_changed(self):
        if self.mode.currentData()=='serial' or self.hotkey.currentData():self.scan_ports()
        self.configure()
        self.update_controls()

    def scan_ports(self):
        with QSignalBlocker(self.port):
            self.port.clear()
            try:devices=secondary.ports()
            except (ImportError,OSError):devices={}
            self.port.addItem('选择串口' if devices else '未发现串口')
            for port,name in devices.items():self.port.addItem(f'{port} · {name}',port)
            self.port.setCurrentIndex(max(0,self.port.findData(self.cfg.get(PORT))))

    def select_port(self):
        self.cfg[PORT]=self.port.currentData()
        self.configure()

    def open_updates(self):
        if rt.state['busy'] or rt.state['live'] or self.closing:return
        self.save()
        self.pulse.stop()
        dialog=Updates(self)
        try:
            if dialog.exec()==QDialog.Accepted and dialog.action:
                QApplication.instance().maintenance_action=dialog.action
                self.close()
        finally:
            dialog.deleteLater()
            if not self.closing:self.pulse.start()

    def open_serial_check(self):
        if rt.state['live'] or self.closing:return
        dialog=SerialCheck(self,self.port.currentData(),self.baud.currentData())
        try:
            if dialog.exec()==QDialog.Accepted and dialog.apply_btn.isEnabled():
                self.scan_ports()
                index=self.port.findData(dialog.port.currentData())
                if index < 1:
                    rt.state['status']='测试串口已断开，请重新连接后再测试'
                    return
                self.port.setCurrentIndex(index)
                self.baud.setCurrentIndex(self.baud.findData(dialog.baud.currentData()))
                self.save()
                rt.state['status']=f'{self.port.currentData()} · {self.baud.currentData()} 波特已应用'
                self.sync()
        finally:
            dialog.stop()
            dialog.deleteLater()

    def change_source(self):
        self.refresh()
        self.configure()
        self.update_controls()

    def refresh_source(self):
        if IS_MAC:
            if self.source.currentData()=='video':mac_ui.select_video(self)
            elif not mac_ui.permission(self):return
        self.refresh()
        self.configure()
        self.update_controls()

    def refresh(self):
        card=self.source.currentData()=='card'
        self.view.video=self.source.currentData()=='video'
        self.view.card=card
        self.view.update()
        self.source_title.setText('视频设备' if card else '捕获窗口')
        self.refresh_btn.setText('刷新采集卡' if card else '刷新窗口')
        self.format.setVisible(card)
        self.rate.setVisible(card)
        self.capture_format.setVisible(card)
        self.tip.setText('自动格式在超过 120 FPS 时优先使用 MJPEG。实际速度请看「采集帧率」。' if card else
                         '切回主屏上的目标窗口可查看悬浮框。窗口变化后可刷新列表。')
        if IS_MAC and card:
            self.tip.setText('悬停设备查看可用档位。首次使用请刷新并允许相机访问。')
        if self.view.video:
            self.source_title.setText('本地录像')
            self.refresh_btn.setText('选择录像…')
            self.tip.setText('循环播放，仅做本地识别和预览录制。回放期间关闭串口和 UDP 输出。')
            with QSignalBlocker(self.target):
                self.target.clear()
                path=self.cfg.get('video')
                if isinstance(path,str) and path and Path(path).is_file():self.target.addItem(Path(path).name,path)
            self.target.setToolTip(self.target.currentData() or '')
            return
        with QSignalBlocker(self.target):
            old=self.target.currentData()
            self.target.clear()
            self.target.addItem('请选择视频设备' if card else '请选择窗口')
            try:
                if card:
                    for key,(idx,name) in realtime.devices().items():
                        self.target.addItem(f'{name}  ·  {idx}',key)
                    index=self.target.findData(self.cfg.get(DEVICE))
                    if IS_MAC and index<1 and not self.cfg.get(DEVICE):
                        matches=[i for i in range(1,self.target.count()) if self.target.itemText(i).rsplit('  ·  ',1)[0]==self.cfg.get('cardName')]
                        if len(matches)==1:index=matches[0]
                    if self.target.count()==1:self.tip.setText('没有发现视频设备，请检查连接后刷新。')
                else:
                    windows=realtime.windows()
                    title=self.cfg.get(WINDOW)
                    for hwnd,name in windows.items():
                        if IS_MAC or int(hwnd)!=int(self.winId()):self.target.addItem(name,hwnd)
                    index=self.target.findData(old) if old and windows.get(old)==title else -1
                    if index<1 and title and list(windows.values()).count(title)==1:
                        index=self.target.findText(title)
                self.target.setCurrentIndex(max(index,0))
            except Exception as exc:
                self.tip.setText(f'刷新失败 · {exc}')
        self.target.setToolTip(self.target.currentText())
        if IS_MAC and self.source.currentData()=='card':mac_ui.camera_options(self)

    def select_target(self):
        if self.source.currentData()=='card':
            self.cfg[DEVICE]=self.target.currentData()
            if IS_MAC:self.cfg.pop('cardName',None)
        else:self.cfg[WINDOW]=self.target.currentText() if self.target.currentData() else ''
        self.target.setToolTip(self.target.currentText())
        if IS_MAC and self.source.currentData()=='card':mac_ui.camera_options(self)
        self.configure()

    def manage_profiles(self):
        self.save()
        dlg=Profiles(self,FILE.parent/'profiles',self.cfg)
        self.pulse.stop()
        try:
            accepted=dlg.exec()
        finally:
            self.pulse.start()
        if accepted:
            self.apply_profile(dlg.selected)

    def apply_profile(self,config):
        # Rebuild the controls from the snapshot using the same path as startup.
        # The inference worker still owns the previous model until switch_model succeeds.
        if catalog.configured_file(config) not in catalog.scan()[0]:
            rt.state['status']='配置所需的模型缺失或无法读取，已保留当前设置'
            return
        current={k:rt.state[k] for k in ('game','inputWidth','redSize','selection','hasHeads','hasTargets')}
        app=QApplication.instance()
        try:
            new=Panel(config)
        finally:
            rt.state.update(current)
        for timer in (self.poll,self.pulse,self.view_timer,self.save_timer):
            timer.stop()
        app.removeEventFilter(self)
        app.panel=new
        new.move(self.pos())
        new.show()
        new.switch_model()
        new.sync()
        self.hide()
        self.deleteLater()

    def refresh_models(self):
        current=model_key(rt.state) or self.requested_file
        self.library,self.model_errors=catalog.scan()
        model_panel.populate(self.model,self.library,self.model_errors,current)
        count=len(self.library)-int(catalog.DUAL in self.library)
        rt.state['status']=f'已读取 {count} 个 ONNX 模型，{len(self.model_errors)} 个不可用'
        if current in self.library:
            self.switch_model()
        else:
            rt.state['status']+=' · 当前文件缺失，请选择其他模型'
        self.update_controls()

    def choose_classes(self):
        current=rt.state.get('selection')
        if not current or rt.state['busy']:return
        dlg=model_panel.Classes(self,current)
        self.pulse.stop()
        try:
            if dlg.exec():
                self.queue_selection(dlg.result_choice)
        finally:
            self.pulse.start()
            dlg.deleteLater()

    def queue_selection(self,choice):
        s=rt.state
        if s['busy'] or s['pending']:return
        if choice==s.get('selection') and s['ready']:return
        s.update(busy=True,status='正在应用类别…' if model_key(s)==choice.spec.file else
                 '正在加载模型，首次构建引擎可能需要几分钟…')
        rt.jobs.put((choice,None))
        self.sync()

    def switch_model(self):
        spec=self.library.get(self.model.currentData())
        if spec:self.queue_selection(catalog.selection(spec,self.cfg))

    def configure(self):
        for k,slider in self.sliders.items():
            x=slider.value()
            if k not in ('dx','dy'):rt.state[k]=x
        rt.state['offset']=(self.sliders['dx'].value(),self.sliders['dy'].value())
        self.tuning=tracking.settings(dict(motionCompensation=self.compensation.isChecked(),
                                           **{k:w.value() for k,w in self.fields.items()}))
        self.curve.set_params(self.tuning,self.speed.currentData(),rt.state['aimRadius'])
        self.refresh_pages()
        rt.state['preprocess']=self.preprocess.currentData()
        obj=rt.stream
        if obj and obj.link and obj.link.radius!=rt.state['aimRadius']:
            obj.link.radius=rt.state['aimRadius']
            self.view.update()
            if not obj.card:rt.overlay.update()
        rt.state['track']['enabled']=self.marks.isChecked() and self.mode.currentData()=='off'
        self.saved.setText('保存中…')
        self.save_timer.start()

    def save(self):
        self.save_timer.stop()
        self.cfg.update({k:s.value() for k,s in self.sliders.items()})
        choice=rt.state.get('selection')
        if choice and rt.state['ready']:
            self.cfg['modelFile']=choice.spec.file
            if not isinstance(self.cfg.get('modelClasses'),dict):self.cfg['modelClasses']={}
            self.cfg['modelClasses'][choice.spec.file]=choice.record()
        self.cfg.update(game=rt.state['game'],source=self.source.currentData(),mode=self.mode.currentData(),
                        preprocess=self.preprocess.currentData(),inputWidth=rt.state['inputWidth'],
                        redSize=rt.state['redSize'],red640=rt.state['redSize']==640,focusCrop=False,
                        cardReference=self.reference.currentData(),followSpeed=self.speed.currentData(),tracking=self.tuning,
                        hostButton=self.hotkey.currentData(),automatic=self.automatic.isChecked(),
                        holdTrigger=self.trigger.isChecked(),
                        udp=self.udp.isChecked(),marks=self.marks.isChecked(),key=rt.state['track']['key'],
                        format=self.format.currentData(),rate=self.rate.currentData(),baud=self.baud.currentData(),
                        captureFormat=self.capture_format.currentData(),
                        width=self.normalGeometry().width(),height=self.normalGeometry().height())
        data=json.dumps(self.cfg,ensure_ascii=False,indent=2).encode('utf8')
        file=QSaveFile(str(FILE))
        if not file.open(QIODevice.WriteOnly) or file.write(data)!=len(data) or not file.commit():
            self.saved.setText('保存失败')
            self.saved.setToolTip(file.errorString())
            return
        self.saved.setText('配置已保存')
        self.saved.setToolTip(str(FILE))

    def bind(self):
        self.binding=True
        self.key_button.setText('请按键 · Esc 取消')

    def finish_binding(self,code=None,name=None):
        self.binding=False
        if code:
            kind='mouse' if code in (1,2,4,5,6) else 'key'
            rt.state['track']['key']=dict(kind=kind,code=code,name=name)
            self.configure()
        self.key_button.setText(rt.state['track']['key']['name'])

    def eventFilter(self,watched,e):
        if self.binding:
            if e.type()==QEvent.ApplicationDeactivate:
                self.finish_binding()
            if e.type()==QEvent.KeyPress:
                if e.isAutoRepeat():return True
                code=virtual_key(e.nativeVirtualKey()) if IS_MAC else e.nativeVirtualKey()
                if e.key()==Qt.Key_Escape:self.finish_binding()
                elif code and code<255 and code!=123:
                    name=QKeySequence(e.key()).toString() or f'VK {code}'
                    self.finish_binding(code,name)
                return True
            if e.type()==QEvent.MouseButtonPress:
                pair={Qt.LeftButton:(1,'鼠标左键'),Qt.RightButton:(2,'鼠标右键'),Qt.MiddleButton:(4,'鼠标中键'),
                      Qt.BackButton:(5,'鼠标侧键 1'),Qt.ForwardButton:(6,'鼠标侧键 2')}.get(e.button())
                if pair:self.finish_binding(*pair)
                return True
        return super().eventFilter(watched,e)

    def update_controls(self):
        s=rt.state
        live=s['live']
        self.test_port.setEnabled(not live)
        self.test_port.setToolTip('请先停止识别再测试串口' if live else '独立检查 MAKCU 连接与鼠标位移')
        heads=s['hasHeads']
        video=self.source.currentData()=='video'
        output=s['hasTargets'] and not video
        self.output_fields.setEnabled(output)
        self.output_hint.setVisible(not output)
        self.output_hint.setText('本地录像回放不发送串口或 UDP 数据。' if video else '仅显示检测框。请在「视频源 → 类别与瞄准」中勾选需要瞄准的类别。')
        self.conf_caption.setText('非头部置信度')
        card=self.source.currentData()=='card'
        mode=self.mode.currentData() if output else 'off'
        serial=mode=='serial'
        auto=mode!='off' and self.automatic.isChecked()
        trigger=self.trigger_active()
        need_key=mode!='off' and (not auto or trigger)
        remote=need_key and bool(self.hotkey.currentData())
        invalid_key=trigger and (self.hotkey.currentData()=='left' or
                                 (not remote and s['track']['key']['code']==1))
        needs_port=serial or remote
        idle=not (s['busy'] or s['pending'])
        if IS_MAC:self.measure.setEnabled(idle and not live and not self.view.recorder)
        self.updates.setEnabled(idle and not live)
        self.updates.setToolTip(('同步 GitHub、修复依赖和管理权限' if IS_MAC else '同步 GitHub、安装依赖和驱动') if idle else '请先停止识别或等待任务完成')
        self.model.setEnabled(idle and (s['ready'] or s.get('model_failed',False)))
        self.profiles.setEnabled(idle and not live and not self.view.recorder and self.model.isEnabled())
        choice=s.get('selection')
        self.rescan.setEnabled(idle and not live and self.model.isEnabled())
        self.class_button.setEnabled(idle and not live and bool(choice) and s['ready'])
        self.fixed_hint.setText(model_panel.crop_hint(choice.spec) if choice else '固定中心 640×640')
        self.classes_text.setText(model_panel.summary(choice))
        desc=choice.spec.description if choice else '请添加 ONNX 文件后刷新目录'
        self.classes_text.setToolTip(desc)
        self.model.setToolTip(desc)
        fixed_cpu=IS_MAC or (s['ready'] and not s.get('cuda_available',False))
        self.preprocess.setVisible(not fixed_cpu)
        self.cpu_hint.setVisible(fixed_cpu)
        self.cpu_hint.setText(s.get('gpu_warning') or '预处理  ·  CPU / OpenCV')
        self.preprocess.setEnabled(idle and s.get('cuda_available',False))
        self.preprocess.setToolTip(s.get('gpu_warning') or (
            '自动模式对窗口和采集卡的 640×640 中心区域优先使用 CUDA 缩放。\n各模式均保留 GPU 推理。'
            if s.get('cuda_available') else '当前使用 OpenCV 预处理。CUDA 预处理需要 TensorRT 和 NVRTC。'))
        for w in (self.source,self.target,self.format,self.rate,self.capture_format,self.refresh_btn):w.setEnabled(not live)
        for w in (self.port,self.scan,self.baud,self.port_title):
            w.setVisible(needs_port)
            w.setEnabled(not live)
        self.mode.setEnabled(output and not live)
        self.reference.setVisible(card and self.mode.currentData()!='off')
        self.reference.setEnabled(not live)
        following=card and mode!='off' and self.reference.currentData()=='centre'
        self.follow_fields.setEnabled(following and not live)
        self.fields['feedbackMs'].setEnabled(serial)
        self.follow_hint.setText(
            '当前模型仅支持画面识别，以下参数未启用。' if not output else
            '窗口模式按上一帧目标计算。以下设置仅用于采集卡。' if not card else
            '仅检测模式不启用跟随。可在“输出”页切换模式。' if mode=='off' else
            '在“输出”中选择固定画面中心后生效。' if not following else
            '正在识别，停止后可调整。预测时间为 0 时不提前。' if live else
            '模拟模式不使用串口反馈。悬停可查看取值范围。' if not serial else
            '拖动滑条或输入数值。悬停查看说明和默认值。')
        self.detect_hint.setText('在「类别与瞄准」中选择头部类别，启用头部阈值。' if not heads else
                                 '头框按中心缩放。降低置信度可保留更多检测框。')
        self.offset_hint.setText('采集卡直接标注原画面，窗口偏移不生效。' if card else
                                 '仅影响悬浮层。正值向右或向下移动。')
        self.marks.setVisible(output and mode=='off')
        self.marks.setEnabled(not live)
        self.automatic.setVisible(output and mode!='off')
        self.trigger.setVisible(mode!='off' and self.trigger_supported())
        self.trigger.setEnabled(following and not live)
        self.radius_row.setVisible(output and mode!='off')
        self.automatic.setEnabled(not live)
        self.key_title.setText('扳机键' if trigger and auto else '跟随与扳机' if trigger else '热键')
        self.key_title.setVisible(need_key or (output and mode=='off' and self.marks.isChecked()))
        self.hotkey.setVisible(need_key)
        self.hotkey.setEnabled(not live and need_key)
        self.key_button.setVisible(not remote and not self.key_title.isHidden())
        self.key_button.setEnabled(output and not live)
        if mode!='off':self.udp.setChecked(True)
        self.udp.setEnabled(not live and output and mode=='off')
        for k in ('headConf','headSize'):self.controls[k].setEnabled(heads)
        for k in ('dx','dy'):self.controls[k].setEnabled(not card)
        shown={r.category for r in choice.rules if r.visible} if choice else set()
        self.legend.setVisible(catalog.BODY in shown)
        self.head_legend.setVisible(catalog.HEAD in shown)
        self.item_legend.setVisible(catalog.ITEM in shown)
        help_text=('' if not output else
            ('无需按键，'+('将发送真实鼠标位移。' if serial else '只显示黄色指针。')+
             'F12 停止。') if auto else
            '需在串口测试中确认 MAKCU 能读到此 Ctrl。主机软件映射可能无法读取。' if remote and self.hotkey.currentData() in secondary.CTRL_KEYS else
            ('按住主机鼠标键，松开停止。'+('会发送真实位移。' if serial else '仅显示黄色指针。')) if remote else
            '按住副机热键时按中心偏移连续输出相对位移，偏移持续不变会暂停。' if serial and card and self.reference.currentData()=='centre' else
            '设备会输出实际相对位移。每次按住热键前，先让主机指针位于画面中心。' if serial else
            '按住热键显示黄色指针，松开隐藏。模拟模式不会移动系统鼠标。' if mode=='preview' else
            '瞄准点坐标只发往本机 127.0.0.1。')
        if trigger:
            help_text=('请将扳机键改为左键以外的按键。' if invalid_key else
                ('自动跟随，按住才触发。' if auto else '按住时跟随并触发。')+
                ('对准头框后真实单击左键。' if serial else '仅模拟计数，不点击。')+
                '同一目标只触发一次。F12 停止。')
        if serial:
            help_text+=('切换程序或最小化后串口仍会输出。' if card else
                        '后台继续识别，窗口在前台时才发送串口指令。')
        self.output_help.setText(help_text)
        self.run.setEnabled(live or (idle and not invalid_key and s['ready'] and bool(self.target.currentData())
                                     and (not needs_port or bool(self.port.currentData()))))
        name='stop' if live else 'run'
        if self.run.objectName()!=name:
            self.run.setObjectName(name)
            self.run.style().unpolish(self.run)
            self.run.style().polish(self.run)
        self.run.setText('停止识别    F12' if live else '开始 · 真实位移与单击' if trigger and serial
                         else '开始 · 仅模拟跟随与单击' if trigger else '开始自动吸附 · 真实位移' if auto and serial
                         else '开始自动吸附 · 仅模拟' if auto else '开始识别 · 串口输出' if serial else '开始识别')
        for w in (self.shot,self.open_file):w.setEnabled(idle and s['ready'])
        for w in (self.toggle,self.export):w.setEnabled(bool(rt.png) and idle)

    def open_recordings(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(RECORDINGS))):
            QMessageBox.warning(self,'无法打开录像目录',str(RECORDINGS))

    def toggle_recording(self):
        if self.view.recorder:
            self.view.recorder.stop()
            self.update_recording()
            return
        stream=rt.stream
        self.view.sync()
        if not stream or stream.stop.is_set() or not rt.state['live'] or not self.view.item:
            self.update_recording()
            return
        recorder=Recording(RECORDINGS,stream)
        self.view.recorder=recorder
        self.view.sync()
        recorder.finished.connect(self.recording_finished)
        self.res.setStyleSheet('color:#ff798a')
        recorder.start()
        self.update_recording()

    def recording_finished(self):
        recorder=self.view.recorder
        if not recorder:return
        self.view.recorder=None
        self.saved_until=0 if recorder.error else time.perf_counter()+5
        self.res.setStyleSheet('')
        self.folder_btn.setEnabled(RECORDINGS.is_dir())
        self.folder_btn.setToolTip(str(RECORDINGS if recorder.error else recorder.path))
        self.update_recording()
        recorder.deleteLater()
        if recorder.error:
            QMessageBox.warning(self,'录制失败',recorder.error)

    def update_recording(self):
        recorder=self.view.recorder
        if recorder:
            stopping=recorder.stopping.is_set() or recorder.stream.stop.is_set()
            seconds=int(time.perf_counter()-recorder.started_at)
            self.record_btn.setText('保存中…' if stopping else '结束录制')
            self.record_btn.setEnabled(not stopping)
            self.res.setText('正在保存录像…' if stopping else f'● 录制中 {seconds//60:02d}:{seconds%60:02d}')
        else:
            self.record_btn.setText('开始录制')
            self.record_btn.setEnabled(bool(rt.state['live'] and self.view.item))
            self.res.setText('录像已保存' if time.perf_counter()<self.saved_until else '中心预览 640×640')

    def start_stop(self):
        if rt.state['live']:
            rt.stop_live()
            return
        if not self.target.currentData():return
        if IS_MAC and not mac_ui.permission(self):return
        card=None
        handle=None
        if self.source.currentData()=='card':
            fmt=self.format.currentData()
            w,h=(0,0) if fmt=='auto' else map(int,fmt.split('x'))
            card=(self.target.currentData(),w,h,self.rate.currentData(),self.capture_format.currentData())
        elif self.view.video:
            handle=self.target.currentData()
        else:
            hwnd=self.target.currentData()
            if realtime.windows().get(hwnd)!=self.target.currentText():
                self.refresh()
                rt.state['status']='窗口已关闭或标题改变，请重新选择窗口'
                return
            handle=int(hwnd)
        try:
            rt.overlay.hide()
            rt.start_live(handle,card,self.mode.currentData(),self.port.currentData(),
                          self.baud.currentData(),self.udp.isChecked(),self.reference.currentData(),
                          self.speed.currentData(),self.hotkey.currentData() or None,self.tuning,self.automatic.isChecked(),
                          self.trigger_active())
            self.save()
            self.sync()
        except Exception as exc:
            rt.state['status']=str(exc)


    def sync(self):
        s=rt.state
        obj=rt.stream
        if not s['busy'] and (s['ready'] or s.get('model_failed',False)):
            current=model_key(s)
            if current and self.model.currentData()!=current:
                with QSignalBlocker(self.model):
                    self.model.setCurrentIndex(self.model.findData(current))
            if s['ready'] and s.get('selection') and getattr(self,'saved_choice',None)!=s['selection']:
                self.saved_choice=s['selection']
                self.save()
        self.update_controls()
        self.engine.setText(' · '.join(filter(None,(s['model'],s['resolution'],s.get('backend'),s['precision']))))
        self.engine.setToolTip(s.get('gpu_warning') or ('CUDA Graph 已启用' if s.get('graph') else '常规推理'))
        is_live=s['live']
        self.indicator.setText(('识别中' if self.isActiveWindow() else '后台识别中') if is_live else
                               '处理中' if s['busy'] else '已就绪' if s['ready'] else '未就绪')
        self.info.setFixedHeight(44 if '失败' in s['status'] or '错误' in s['status'] else 24)
        self.info.setText(s['status'])
        self.info.setToolTip(s['status']+'\n'+'\n'.join(s['trace']))
        if self.was_live!=is_live:
            if is_live:self.pages.setCurrentIndex(0)
            self.view.update()
            self.was_live=is_live
        if s['version']!=self.version:
            self.version=s['version']
            self.pages.setCurrentIndex(0)
            self.raw=True
            self.toggle_image()
        metrics=obj.metrics.snapshot() if obj else {}
        self.last_metrics=metrics
        data=(metrics.get('capture'),metrics.get('detect'),metrics.get('model',[None])[0],
              metrics.get('pipeline',[None])[0])
        for w,trend,value in zip(self.values,self.trends,data):
            measured=value if is_live else None
            w.setText(str(measured) if measured is not None else '—')
            trend.sample(measured)
        self.refresh_pages()
        key=s['track']['key']['name']
        mode=self.mode.currentData()
        if mode!='off' and self.hotkey.currentData():
            key='主机'+secondary.HOST_KEYS[self.hotkey.currentData()]
        self.update_recording()
        if obj:
            item=obj.preview
            self.res.setToolTip(f'视频源 {item[2]} × {item[3]}' if item else '')
            self.summary.setText(('自动吸附 · ' if obj.link.automatic else '')+obj.link.status if obj.link else s['track']['status'] if s['track']['enabled'] and s['hasTargets'] else
                                 'UDP 47831  ·  '+s['udpStatus'] if s['udp'] else '仅显示检测结果')
            if obj.link and obj.link.shot:
                shot=obj.link.shot
                action='单击指令' if obj.link.device else '模拟触发'
                self.summary.setText(f'{key} · {shot.status} · {action} {shot.count} 次\n'+obj.link.status.splitlines()[0])
            source=f'采集卡 {obj.pixel_format}' if obj.card else '本地录像' if obj.video else s['layer']
            if obj.card and obj.card[3] and metrics.get('capture',0)<obj.card[3]*.9 and metrics.get('capture'):
                source+=f' · 低于请求的 {obj.card[3]} FPS'
            out=f"   ·   绘制 {s['draw']} ms" if s['draw'] is not None and (not obj.card or self.pages.currentIndex()==0) else ''
            stats=metrics.get('pipeline')
            delay=f'接帧到出框 P95 {stats[1]:.1f} ms   ·   ' if stats else ''
            self.footer.setText(f"{obj.processing}   ·   {source}{out}   ·   {delay}帧覆盖 {metrics.get('overwrite',0)}%   ·   F12 停止识别")
        else:
            self.res.setToolTip('固定取原图中心，窗口空间不足时等比显示')
            self.summary.setText('本地录像 · 仅预览' if self.view.video else '仅画面识别  ·  在「类别与瞄准」中勾选目标' if not s['hasTargets'] else
                                 f'按住 {key} · 每个目标单击一次' if self.trigger_active() else
                                 '自动吸附  ·  无需按键  ·  F12 停止' if mode!='off' and self.automatic.isChecked() else
                                 f'黄色指针模拟  ·  按住 {key} 显示' if mode=='preview' else
                                 f'MAKCU  ·  {self.port.currentData() or "请在输出中选择串口"}  ·  {key}' if mode=='serial'
                                 else 'UDP  ·  127.0.0.1:47831' if self.udp.isChecked() else '仅显示检测结果')
            accel='CUDA Graph 已启用    ·    ' if s.get('graph') else ''
            self.footer.setText('5 秒后截取主屏，请切回目标窗口' if s['pending'] else
                                accel+f'F12  截图或停止识别     ·     {self.paste_key}  粘贴图片     ·     关闭面板退出程序')

    def tick(self):
        rt.tick()
        key=realtime.key_down
        pressed=key(123) or (key(17) and key(18) and key(119))
        if pressed and not self.last_key and not self.binding:rt.trigger('快捷键')
        self.last_key=pressed

    def delay(self):
        rt.state['pending']=True
        self.sync()
        QTimer.singleShot(5000,rt.delayed)

    def open_image(self):
        path,_=QFileDialog.getOpenFileName(self,'选择图片','','图片 (*.jpg *.jpeg *.png *.webp)')
        if path:self.submit(Path(path))

    def submit(self,data):
        s=rt.state
        if s['busy'] or s['pending'] or not s['ready']:return
        try:
            if isinstance(data,Path):
                if data.stat().st_size>25_000_000:raise ValueError('图片超过 25 MB')
                data=data.read_bytes()
            if len(data)>25_000_000:raise ValueError('图片超过 25 MB')
            s.update(busy=True,status='正在识别图片…')
            rt.jobs.put((data,False))
        except (OSError,ValueError) as exc:s['status']=str(exc)

    def toggle_image(self):
        self.raw=not self.raw
        self.view.still=QImage.fromData(rt.original if self.raw else rt.png)
        self.view.update()
        self.toggle.setText('查看标注' if self.raw else '查看原图')

    def export_image(self):
        path,_=QFileDialog.getSaveFileName(self,'保存标注图','FrameLive.png','PNG (*.png)')
        if path:
            try:Path(path).write_bytes(rt.png)
            except OSError as exc:rt.state['status']=str(exc)

    def dragEnterEvent(self,e):
        if e.mimeData().hasUrls() and e.mimeData().urls()[0].isLocalFile():e.acceptProposedAction()

    def dropEvent(self,e):
        self.submit(Path(e.mimeData().urls()[0].toLocalFile()))

    def keyPressEvent(self,e):
        if e.matches(QKeySequence.Paste):
            image=QApplication.clipboard().image()
            if not image.isNull():
                buff=QBuffer()
                buff.open(QIODevice.WriteOnly)
                image.save(buff,'PNG')
                self.submit(bytes(buff.data()))
        else:super().keyPressEvent(e)

    def closeEvent(self,e):
        if not self.closing:
            self.closing=True
            rt.stop_live()
            self.poll.stop()
            self.pulse.stop()
            self.view_timer.stop()
            if self.view.recorder:
                self.view.recorder.stop()
                self.view.recorder.wait()
                self.recording_finished()
            self.save()
            rt.overlay.hide()
            QApplication.instance().removeEventFilter(self)
            QApplication.quit()
        e.accept()


def main():
    guard=rt.single_instance()
    if guard is None:return 0
    app=QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setApplicationName('FrameLive')
    if IS_MAC:
        import mac_media
        mac_ui.migrate(FILE.parent)
        mac_ui.install_presets(FILE.parent)
        mac_media.install(app)
    app.panel=Panel()
    rt.initialize(app)
    app.aboutToQuit.connect(rt.shutdown)
    app.panel.show()
    result=app.exec()
    maintenance.on_exit(getattr(app,'maintenance_action',None))
    return result


if __name__=='__main__':
    sys.exit(main())
