"""Compile the small local search banner at package time, with no runtime cache."""
import sys
import gi
gi.require_version('GdkPixbuf','2.0')
from gi.repository import GdkPixbuf

if __name__=='__main__':
    _,source,target=sys.argv
    art=GdkPixbuf.Pixbuf.new_from_file_at_scale(source,768,432,False)
    if (art.get_width(),art.get_height())!=(768,432) or not art.savev(target,'png',['compression'],['6']):
        raise RuntimeError('search header build failed')
