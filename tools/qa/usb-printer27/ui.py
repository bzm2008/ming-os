"""Ming Tools real Print page and the clicked diagnostic window. No host display."""
import os,subprocess,sys,time
from pathlib import Path
import gi
gi.require_version('Gtk','4.0');gi.require_version('Adw','1');from gi.repository import Gtk,Adw,GLib
assert os.geteuid()!=0 and os.environ.get('DISPLAY','').startswith(':')
sys.path.insert(0,'/src/apps/ming-tools')
from ui import Window
app=Adw.Application(application_id='org.mingos.QAPrinterTest')
state={'clicked':False,'passed':False}
def find(widget,label):
 if isinstance(widget,Gtk.Button) and widget.get_label()==label:return widget
 child=widget.get_first_child()
 while child:
  result=find(child,label)
  if result:return result
  child=child.get_next_sibling()
 return None

def activate(_app):
 win=Window(app,page='print');win.present()
 def click():
  button=find(win,'检测 USB 打印机')
  assert button is not None and button.get_sensitive()
  button.emit('clicked');state['clicked']=True
  return False
 def proof():
  if not state['clicked']:return True
  r=subprocess.run(['xdotool','search','--onlyvisible','--name','USB 打印机检测'],capture_output=True,text=True)
  if r.returncode:return True
  window=r.stdout.splitlines()[-1]
  subprocess.run(['xdotool','windowraise',window],check=False)
  subprocess.run(['scrot','-o',sys.argv[1]],check=True,timeout=5)
  state['passed']=True;app.quit();return False
 GLib.timeout_add(600,click);GLib.timeout_add_seconds(5,proof);GLib.timeout_add_seconds(25,lambda:(app.quit(),False)[1])
app.connect('activate',activate)
app.run([sys.argv[0]])
assert state['passed'],state
