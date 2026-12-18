/* QA-only visual mechanism fixture; not application code. */
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/Xrender.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
static double now(void){struct timespec s;clock_gettime(CLOCK_MONOTONIC,&s);return s.tv_sec+s.tv_nsec/1e9;}
static unsigned long pixel(XRenderDirectFormat f,unsigned r,unsigned g,unsigned b){
 return (((r*f.redMask+127)/255ul)<<f.red)|(((g*f.greenMask+127)/255ul)<<f.green)|
        (((b*f.blueMask+127)/255ul)<<f.blue)|((unsigned long)f.alphaMask<<f.alpha);
}
static unsigned long sample(Display*d,Window root){XImage*i=XGetImage(d,root,640,110,1,1,AllPlanes,ZPixmap);assert(i); unsigned long p=XGetPixel(i,0,0);XDestroyImage(i);return p;}
int main(void){
 Display*d=XOpenDisplay(NULL);assert(d);int s=DefaultScreen(d);Window root=RootWindow(d,s);
 XSetWindowBackground(d,root,0x38678b);XClearWindow(d,root);XSelectInput(d,root,SubstructureNotifyMask);XSync(d,False);assert(sample(d,root)==0x38678b);
 for(int depth=24;depth<=32;depth+=8){
  XVisualInfo vi;assert(XMatchVisualInfo(d,s,depth,TrueColor,&vi));
  XRenderPictFormat*f=XRenderFindVisualFormat(d,vi.visual);assert(f&&f->type==PictTypeDirect&&f->depth==depth);
  assert(f->direct.redMask==255&&f->direct.greenMask==255&&f->direct.blueMask==255);
  Colormap cm=XCreateColormap(d,root,vi.visual,AllocNone);assert(cm);
  unsigned long pale=pixel(f->direct,247,252,250), black=pixel(f->direct,0,0,0);
  for(int mode=0;mode<3;mode++){
   XSetWindowAttributes a={.background_pixel=black,.override_redirect=True,.colormap=cm};
   Window w=XCreateWindow(d,root,480,72,320,76,0,depth,InputOutput,vi.visual,CWBackPixel|CWOverrideRedirect|CWColormap,&a);
   XWindowAttributes actual;assert(XGetWindowAttributes(d,w,&actual)&&actual.depth==depth&&actual.visual==vi.visual&&actual.override_redirect);
   if(mode!=0){XSetWindowBackground(d,w,pale);XSync(d,False);}
   assert(sample(d,root)==0x38678b);
   XMapWindow(d,w);XSync(d,False);
   XEvent e;do{XNextEvent(d,&e);}while(e.type!=MapNotify||e.xmap.window!=w);
   double map=now();unsigned long initial=sample(d,root);
   printf("depth=%d xid=0x%lx mode=%d map=%.6f first_sample=%.6f first_rgb=#%06lx\n",depth,w,mode,map,now(),initial);
   assert(initial==(mode==0?0:0xf7fcfa));
   GC gc=XCreateGC(d,w,0,NULL);
   if(mode==2){
    XSetForeground(d,gc,black);XFillRectangle(d,w,gc,0,0,320,76);XSync(d,False);
    unsigned long forced=sample(d,root);printf("xid=0x%lx explicit-renderer-black=#%06lx\n",w,forced);assert(forced==0);
   }
   usleep(100000);
   XSetForeground(d,gc,pale); XFillRectangle(d,w,gc,0,0,320,76);XSync(d,False);
   unsigned long painted=sample(d,root);
   printf("xid=0x%lx delayed-intended-paint=%.6f rgb=#%06lx\n",w,now(),painted);assert(painted==0xf7fcfa);
   XFreeGC(d,gc);XDestroyWindow(d,w);XSync(d,False);
  }
  XFreeColormap(d,cm);
 }
 XCloseDisplay(d);
}
