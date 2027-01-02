"""Copy one already-authorized ISO from the invoking user's standard cache.

No networking, user-state parsing, mount, install or boot edits. The shell's
existing fresh manifest verification and download lock precede this helper.
"""
import hashlib
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import sys


class Refused(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def open_directory(path):
    path=Path(path)
    require(path.anchor=="/" and ".." not in path.parts,"not an absolute directory")
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    fd=os.open("/",flags)
    try:
        for part in path.parts[1:]:
            child=os.open(part,flags,dir_fd=fd)
            os.close(fd)
            fd=child
        return fd
    except Exception:
        os.close(fd)
        raise


def import_file(source, uid, name, size, digest, destination):
    require(type(uid) is int and uid>=0 and re.fullmatch(r"ming-os-[A-Za-z0-9._-]+\.iso",name)
            and type(size) is int and 0<size<=8*1024**3 and re.fullmatch("[a-f0-9]{64}",digest),
            "invalid authorized identity")
    destination=Path(destination)
    target=destination/(name+"."+digest+".tmp")
    srcfd=open_directory(source)
    try:
        directory=os.fstat(srcfd)
        require(directory.st_uid==uid and directory.st_mode&0o022==0,"unsafe personal cache")
        infd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=srcfd)
    finally:
        os.close(srcfd)
    tmp=None
    with os.fdopen(infd,"rb") as inp:
        item=os.fstat(inp.fileno())
        require(stat.S_ISREG(item.st_mode) and item.st_nlink==1 and item.st_uid==uid
                and item.st_size==size and item.st_mode&0o022==0,"not the invoking user's expected ISO")
        destfd=open_directory(destination)
        try:
            st=os.fstat(destfd)
            require(st.st_uid==os.geteuid() and st.st_mode&0o022==0,"unsafe privileged cache")
            try:
                existing=os.stat(target.name,dir_fd=destfd,follow_symlinks=False)
            except FileNotFoundError:
                existing=None
            if existing is not None:
                require(stat.S_ISREG(existing.st_mode) and existing.st_nlink==1
                        and existing.st_uid==os.geteuid() and existing.st_mode&0o022==0,
                        "unsafe cached prefix")
            tmp=".verified-personal-iso-"+secrets.token_hex(16)
            fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,
                       0o600,dir_fd=destfd)
            h=hashlib.sha256()
            remaining=size
            try:
                with os.fdopen(fd,"wb") as out:
                    while remaining:
                        block=inp.read(min(remaining,1024**2))
                        require(bool(block),"short personal ISO")
                        remaining-=len(block)
                        h.update(block)
                        out.write(block)
                    require(not inp.read(1) and h.hexdigest()==digest,"personal ISO SHA256 mismatch")
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp,target.name,src_dir_fd=destfd,dst_dir_fd=destfd)
                tmp=None
                os.fsync(destfd)
                return target
            finally:
                if tmp is not None:
                    os.unlink(tmp,dir_fd=destfd)
        finally:
            os.close(destfd)


def main(argv):
    require(os.geteuid()==0 and len(argv)==5,"requires privileged verified import")
    uid,name,size,digest,destination=argv
    require(re.fullmatch("[1-9][0-9]{0,9}",uid) and re.fullmatch("[1-9][0-9]{0,10}",size),
            "invalid invoking user or size")
    user=pwd.getpwuid(int(uid))
    home=Path(user.pw_dir)
    require(home.parent==Path("/home") and home.name not in ("",".",".."),"unexpected personal home")
    import_file(home/".cache/ming-update",user.pw_uid,name,int(size),digest,Path(destination))


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (Refused,OSError,TypeError,KeyError,ValueError):
        print("无法验证普通用户已下载的镜像；不会开始安装。",file=sys.stderr)
        sys.exit(1)
