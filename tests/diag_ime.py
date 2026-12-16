import ctypes, tkinter as tk
from ctypes import wintypes
imm,u=ctypes.windll.imm32,ctypes.windll.user32
for f,a,r in ((u.GetFocus,[],wintypes.HWND),(u.GetAncestor,[wintypes.HWND,wintypes.UINT],wintypes.HWND),(u.GetParent,[wintypes.HWND],wintypes.HWND),(imm.ImmGetContext,[wintypes.HWND],ctypes.c_void_p),(imm.ImmAssociateContextEx,[wintypes.HWND,ctypes.c_void_p,wintypes.DWORD],wintypes.BOOL),(imm.ImmAssociateContext,[wintypes.HWND,ctypes.c_void_p],ctypes.c_void_p)):
    f.argtypes=a; f.restype=r
r=tk.Tk(); c=tk.Canvas(r); c.pack(); t=tk.Text(r); t.pack(); r.update(); c.focus_force(); r.update()
def cn(h):
    b=ctypes.create_unicode_buffer(64); u.GetClassNameW(wintypes.HWND(h),b,64); return (h,b.value,imm.ImmGetContext(h))
f=u.GetFocus(); print("tk",tk.TkVersion,"focus",cn(f),"canvas",cn(c.winfo_id()),"root",cn(r.winfo_id()),"anc",cn(u.GetAncestor(c.winfo_id(),2)),"parent of focus",u.GetParent(f), "anc(focus)",u.GetAncestor(f,2))
for h in (f,):
    print("Ex0",imm.ImmAssociateContextEx(h,None,0),cn(h)); 
    print("Assoc",imm.ImmAssociateContext(h,None),cn(h))
    print("ExDefault",imm.ImmAssociateContextEx(h,None,0x10),cn(h))
    r.update(); print("after update",cn(h))
