"""GitHub and Windows maintenance controls. Never run during capture."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

from PySide6.QtCore import QThread, Signal, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox,QDialog,QFileDialog,QHBoxLayout,QLabel,
    QMessageBox,QPlainTextEdit,QPushButton,QVBoxLayout)
import maintenance as ops


def inspect_environment(report):
    report(f'Python {sys.version.split()[0]}  ·  {sys.executable}')
    report(ops.run(str(ops.PYTHON),'-m','pip','check'))
    for name in ('git','gh'):
        report(ops.run(name,'--version').splitlines()[0] if shutil.which(name,path=ops.tools_env()['PATH'])
               else f'{name} 未安装')
    if ops.IS_MAC:
        import onnxruntime
        import secondary
        report('推理后端 · '+', '.join(onnxruntime.get_available_providers()))
        report('串口 · '+(', '.join(secondary.ports()) or '无'))
        return ops.run('sw_vers')
    report(ops.run('powershell.exe','-NoProfile','-NonInteractive','-Command',
           '[Console]::OutputEncoding=[Text.Encoding]::UTF8; '
           'Get-CimInstance Win32_PnPEntity -Filter "PNPClass=\'Camera\' OR PNPClass=\'Display\' OR '
           'PNPClass=\'Ports\' OR PNPClass=\'Image\'" -ErrorAction Stop | '
           'ForEach-Object { "$($_.Status)  $($_.Name)" }'))
    return '环境检测完成。未连接的设备不会列出。'


def driver(path):
    file=Path(path).resolve(strict=True)
    if file.suffix.lower()!='.inf' or not file.is_file():raise ValueError('请选择 INF 驱动文件。')
    # Pass the path as data. Only system PnPUtil is elevated.
    env=ops.tools_env()
    env['FRAMELIVE_DRIVER']=str(file)
    script=r"""
    $ErrorActionPreference='Stop'
    $exe=Join-Path $env:WINDIR 'System32\pnputil.exe'
    $arg='/add-driver "'+$env:FRAMELIVE_DRIVER+'" /install'
    $p=Start-Process -FilePath $exe -ArgumentList $arg -Verb RunAs -WindowStyle Hidden -Wait -PassThru
    exit $p.ExitCode
    """
    code=subprocess.run([str(Path(os.environ['WINDIR'])/'System32/WindowsPowerShell/v1.0/powershell.exe'),
                         '-NoProfile','-NonInteractive','-Command',script],
                        env=env,creationflags=subprocess.CREATE_NO_WINDOW).returncode
    if code==3010:return 'Windows 要求重启电脑以完成安装。'
    if code:raise RuntimeError(f'驱动安装取消或失败，返回码 {code}。请检查文件、签名和管理员授权。')
    return 'Windows 已处理驱动包。请点“检测环境”核对设备状态。'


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
        title('GitHub  ·  项目同步')
        buttons(('检查更新',lambda:self.run_job(lambda out:ops.sync('check',out))),('拉取更新',lambda:self.run_job(lambda out:ops.sync('pull',out))),
                ('上传变更',self.upload),('登录 GitHub',self.login))
        if not (ops.ROOT/'.git').exists():
            hint('本目录没有 Git 记录。请从 GitHub 私有仓库克隆项目后再使用同步功能。')
        elif not self.has_remote():
            buttons(('创建私有仓库并首次上传',self.publish))
        line=QHBoxLayout()
        box.addLayout(line)
        self.pull=QCheckBox('启动时自动拉取')
        self.push=QCheckBox('退出时自动上传')
        prefs=ops.prefs()
        for widget,key in ((self.pull,'pull'),(self.push,'push')):
            widget.setChecked(prefs[key])
            widget.toggled.connect(self.save)
            line.addWidget(widget)
        hint('自动上传仅提交已跟踪的源码、模型和项目说明等改动，并推送本地待发提交。新增或删除文件请手动上传。设备设置、个人配置和虚拟环境留在本机。')
        title('运行环境')
        if ops.IS_MAC:
            buttons(('检测环境',lambda:self.run_job(inspect_environment)),
                    ('修复依赖',lambda:self.reopen('repair')),('安装 Git 工具',self.git_tools))
            title('系统权限')
            def privacy(key):
                return lambda:QDesktopServices.openUrl(QUrl('x-apple.systempreferences:com.apple.preference.security?Privacy_'+key))
            buttons(('相机',privacy('Camera')),('屏幕录制',privacy('ScreenCapture')),('输入监控',privacy('ListenEvent')))
            hint('窗口采集需要屏幕录制权限，采集卡需要相机权限。全局按键不可用时检查输入监控。更新源码后请用 MacBook启动.command 重新构建。')
        else:
            buttons(('检测环境',lambda:self.run_job(inspect_environment)),
                    ('安装基础依赖',lambda:self.reopen('repair')),
                    ('安装 TensorRT',lambda:self.reopen('trt')),
                    ('安装 Git 工具',self.git_tools))
            hint('启动时自动检查依赖清单。手动安装会关闭并重启面板。TensorRT 仅适用于兼容的 NVIDIA 显卡。')
            title('设备驱动')
            buttons(('Windows 驱动更新',lambda:QDesktopServices.openUrl(QUrl('ms-settings:windowsupdate-optionalupdates'))),
                    ('安装本地 INF 驱动',self.choose_driver))
            hint('连接设备后通过 Windows 更新查找驱动。也可选择厂商提供的已签名 INF，按 Windows 提示授权。')
        self.output=QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setStyleSheet('background:#0d151f;color:#b4dccc;border:1px solid #304357;border-radius:6px;padding:7px;')
        box.addWidget(self.output,1)
        buttons(('重启面板',lambda:self.reopen('restart')),('关闭',self.reject))
        if ops.LOG.is_file():
            self.output.setPlainText('\n'.join(ops.LOG.read_text('utf8',errors='replace').splitlines()[-4:]))
        self.status()

    @staticmethod
    def has_remote():
        try:return bool(ops.git('branch','--remotes','--list',f'origin/{ops.BRANCH}'))
        except Exception:return False

    def save(self):
        try:ops.save_prefs(self.pull.isChecked(),self.push.isChecked())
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

    def upload(self):
        try:changes=ops.status()
        except Exception as exc:
            self.result(False,str(exc))
            return
        if QMessageBox.question(self,'确认上传',changes[:1100]+'\n\n提交这些变更并推送本地待发提交？')==QMessageBox.Yes:
            self.run_job(lambda out:ops.sync('push',out))

    def publish(self):
        if QMessageBox.question(self,'首次上传','在当前 GitHub 个人账号创建私有仓库 FrameLive，上传已提交的项目和模型？')==QMessageBox.Yes:
            self.run_job(ops.publish)

    def login(self):
        env=ops.tools_env()
        env.pop('GH_PROMPT_DISABLED',None)
        gh=shutil.which('gh',path=env['PATH'])
        if not gh:
            self.output.appendPlainText('请先安装 Git 工具。')
            return
        if ops.IS_MAC:
            import shlex
            import json
            command=shlex.join([gh,'auth','login','--hostname','github.com','--git-protocol','https','--web'])
            subprocess.Popen(['/usr/bin/osascript','-e','tell application "Terminal" to do script '+json.dumps(command)])
            self.output.appendPlainText('请在终端和浏览器完成 GitHub 授权。')
            return
        subprocess.Popen([gh,'auth','login','--hostname','github.com','--git-protocol','https','--web'],
                         env=env,creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.output.appendPlainText('请在新窗口和浏览器完成 GitHub 授权。')

    def git_tools(self):
        def install(report):
            if ops.IS_MAC:
                if not shutil.which('brew',path=ops.tools_env()['PATH']):
                    raise RuntimeError('请先安装 Homebrew，或自行安装 Git 和 GitHub CLI。')
                return ops.run('brew','install','git','gh',timeout=900)
            for name,exe in [('Git.Git','git'),('GitHub.cli','gh')]:
                if not shutil.which(exe,path=ops.tools_env()['PATH']):
                    report('正在安装 '+name)
                    ops.run('winget','install','--exact','--id',name,'--source','winget',
                            '--accept-source-agreements','--accept-package-agreements','--silent',timeout=900)
            return 'Git 工具已就绪。请登录 GitHub。'
        self.run_job(install)

    def choose_driver(self):
        path,_=QFileDialog.getOpenFileName(self,'选择已签名驱动包中的 INF','','Windows 驱动 (*.inf)')
        if path and QMessageBox.question(self,'安装驱动',f'使用 Windows PnPUtil 为匹配的设备安装驱动？\n{path}')==QMessageBox.Yes:
            self.run_job(lambda _:driver(path))

    def reopen(self,action):
        if action!='restart' and QMessageBox.question(self,'安装依赖','现在关闭面板安装依赖并重启？')!=QMessageBox.Yes:return
        self.action=action
        self.accept()
