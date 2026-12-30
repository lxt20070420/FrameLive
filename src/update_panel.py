"""GitHub and macOS maintenance controls. Never run during capture."""
import shutil
import subprocess
import sys

from PySide6.QtCore import QThread, Signal, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox,QDialog,QHBoxLayout,QLabel,
    QMessageBox,QPlainTextEdit,QPushButton,QVBoxLayout)
import maintenance as ops


def inspect_environment(report):
    report(f'Python {sys.version.split()[0]}  ·  {sys.executable}')
    report(ops.run(str(ops.PYTHON),'-m','pip','check'))
    for name in ('git','gh'):
        report(ops.run(name,'--version').splitlines()[0] if shutil.which(name,path=ops.tools_env()['PATH'])
               else f'{name} 未安装')
    import onnxruntime
    import secondary
    report('推理后端 · '+', '.join(onnxruntime.get_available_providers()))
    report('串口 · '+(', '.join(secondary.ports()) or '无'))
    return ops.run('sw_vers')


class Task(QThread):
    message=Signal(str)
    result=Signal(bool,str)

    def __init__(self,parent,fn):
        super().__init__(parent)
        self.fn=fn

    def run(self):
        try:
            with ops.exclusive():
                text=self.fn(self.message.emit)
            self.result.emit(True,text)
        except Exception as exc:
            self.result.emit(False,str(exc))


class Updates(QDialog):
    def __init__(self,parent):
        super().__init__(parent)
        self.setWindowTitle('FrameLive  ·  更新与环境')
        self.resize(670,575)
        self.task=None
        self.action=None
        self.controls=[]
        box=QVBoxLayout(self)
        box.setContentsMargins(20,18,20,15)
        box.setSpacing(10)
        def title(s):box.addWidget(QLabel(s,objectName='section'))
        def hint(s):
            w=QLabel(s,objectName='small')
            w.setWordWrap(True)
            box.addWidget(w)
        def buttons(*pairs):
            line=QHBoxLayout()
            box.addLayout(line)
            for caption,action in pairs:
                btn=QPushButton(caption)
                btn.setAutoDefault(False)
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(lambda _,f=action:f())
                self.controls.append(btn)
                line.addWidget(btn)
        title('GitHub  ·  获取更新')
        buttons(('检查更新',lambda:self.run_job(lambda out:ops.sync('check',out))),('拉取更新',lambda:self.run_job(lambda out:ops.sync('pull',out))),
                ('登录 GitHub',self.login))
        if not (ops.ROOT/'.git').exists():
            hint('本目录没有 Git 记录。请从 GitHub 克隆项目后再拉取更新。')
        self.pull=QCheckBox('启动时自动拉取')
        self.pull.setChecked(ops.prefs()['pull'])
        self.pull.toggled.connect(self.save)
        box.addWidget(self.pull)
        hint('面板仅检查和拉取更新。模型、设备设置和个人方案保存在本机。')
        title('运行环境')
        buttons(('检测环境',lambda:self.run_job(inspect_environment)),
                ('修复依赖',lambda:self.reopen('repair')),('安装 Git 工具',self.git_tools))
        title('系统权限')
        def privacy(key):
            return lambda:QDesktopServices.openUrl(QUrl('x-apple.systempreferences:com.apple.preference.security?Privacy_'+key))
        buttons(('相机',privacy('Camera')),('屏幕录制',privacy('ScreenCapture')),('输入监控',privacy('ListenEvent')))
        hint('窗口采集需要屏幕录制权限，采集卡需要相机权限。全局按键不可用时检查输入监控。更新源码后请用 MacBook启动.command 重新构建。')
        self.output=QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setStyleSheet('background:#0d151f;color:#b4dccc;border:1px solid #304357;border-radius:6px;padding:7px;')
        box.addWidget(self.output,1)
        buttons(('重启面板',lambda:self.reopen('restart')),('关闭',self.reject))
        if ops.LOG.is_file():
            self.output.setPlainText('\n'.join(ops.LOG.read_text('utf8',errors='replace').splitlines()[-4:]))
        self.status()

    def save(self):
        try:ops.save_prefs(self.pull.isChecked())
        except OSError as exc:QMessageBox.warning(self,'保存失败',str(exc))

    def status(self):
        self.run_job(lambda _:ops.status())

    def run_job(self,fn):
        if self.task:return
        self.output.appendPlainText('正在处理…')
        for w in self.controls:w.setEnabled(False)
        self.task=Task(self,fn)
        self.task.message.connect(self.output.appendPlainText)
        self.task.result.connect(self.result)
        self.task.finished.connect(self.finish)
        self.task.start()

    def result(self,ok,text):
        self.output.appendPlainText(text if ok else '未完成 · '+text)

    def finish(self):
        self.task.deleteLater()
        self.task=None
        for w in self.controls:w.setEnabled(True)

    def done(self,code):
        if self.task:
            self.output.appendPlainText('请等待当前任务结束。')
            return
        super().done(code)

    def login(self):
        env=ops.tools_env()
        env.pop('GH_PROMPT_DISABLED',None)
        gh=shutil.which('gh',path=env['PATH'])
        if not gh:
            self.output.appendPlainText('请先安装 Git 工具。')
            return
        import shlex
        import json
        command=shlex.join([gh,'auth','login','--hostname','github.com','--git-protocol','https','--web'])
        subprocess.Popen(['/usr/bin/osascript','-e','tell application "Terminal" to do script '+json.dumps(command)])
        self.output.appendPlainText('请在终端和浏览器完成 GitHub 授权。')

    def git_tools(self):
        def install(report):
            if not shutil.which('brew',path=ops.tools_env()['PATH']):
                raise RuntimeError('请先安装 Homebrew，或自行安装 Git 和 GitHub CLI。')
            return ops.run('brew','install','git','gh',timeout=900)
        self.run_job(install)

    def reopen(self,action):
        if action!='restart' and QMessageBox.question(self,'安装依赖','现在关闭面板安装依赖并重启？')!=QMessageBox.Yes:return
        self.action=action
        self.accept()
