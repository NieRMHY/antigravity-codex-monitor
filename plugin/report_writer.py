"""Single-file UTF-8 operations pinned to a user-selected local directory."""
from contextlib import ExitStack, contextmanager
import codecs
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import uuid

from codex_paths import codex_home, dsh_home

CHUNK = 1024 * 128
UNLIMITED = -1


def protected_roots(path):
    home = Path.home().resolve()
    yield from (codex_home(), dsh_home(), Path(__file__).resolve().parent)
    for name in ('ANTIGRAVITY_EXECUTABLE_DATA_DIR', 'ANTIGRAVITY_SCRATCH_DIR', 'GEMINI_CLI_HOME',
                 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME',
                 'ProgramData', 'APPDATA', 'LOCALAPPDATA', 'SystemRoot', 'WINDIR',
                 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432'):
        if os.environ.get(name):
            root = Path(os.environ[name]).expanduser().resolve()
            if name == 'LOCALAPPDATA' and path.is_relative_to(root/'Temp'):
                continue
            yield root
    yield from (home / name for name in ('.gemini', '.dsh', '.codex', '.config', '.local/share', '.local/state'))
    if os.name != 'nt':
        yield from map(Path, ('/bin','/dev','/lib','/lib64','/proc','/etc','/private/etc','/sys','/usr',
                              '/sbin','/boot','/opt','/run','/root','/var/lib','/var/log','/var/run',
                              '/private/var/db','/private/var/log','/private/var/run','/Library','/System','/Applications'))
        if sys.platform == 'darwin':
            yield home / 'Library'


def safe_directory(path):
    """Protect both the data directories and ancestors that could encompass them."""
    home = Path.home().resolve()
    if (path == path.parent or home.is_relative_to(path) or path.parent == home
            or path.is_mount() or any(path.is_relative_to(p) or p.is_relative_to(path) for p in protected_roots(path))):
        raise ValueError("Choose a project subfolder outside system, host and Monitor data.")
    protected = {'.gemini','.dsh','.codex','.git','.ssh','.gnupg','.aws','.azure','.kube','.docker',
                 '.system_generated','.config','.credentials','.antigravity','.env','.npm'}
    if any(part.casefold() in protected for part in path.parts):
        raise ValueError("Protected configuration or credential directory.")
    if os.name == 'nt':
        if (len(path.parts)>1 and path.parts[1].casefold() in
                {'windows','program files','program files (x86)','programdata','system volume information','$recycle.bin'}
                or path.resolve(strict=True) != path):
            raise ValueError("Use a canonical local project directory.")


def safe_target(path):
    if (path.name.casefold() in {'auth.json','credentials.json','config.toml','settings.json','mcp_config.json',
                                'transcript.jsonl','transcript_full.jsonl','credentials','known_hosts',
                                'authorized_keys','id_rsa','id_ed25519','desktop.ini','ntuser.dat'}
            or path.suffix.lower() in {'.pem','.key','.pfx','.p12','.kdbx','.sqlite','.sqlite3','.db'}
            or re.match(r'(?i)^(?:passwords?|secrets?|tokens?|credentials?|api[_-]?keys?)\.',path.name)):
        raise ValueError("Protected credentials or control file.")
    for level, parent in enumerate(path.parents, 1):
        if parent.is_mount():
            if level < 3:
                raise ValueError("Choose a deeper project subfolder.")
            break
    if os.path.lexists(path):
        checked_stat(path.lstat())


def checked_stat(info):
    if (not stat.S_ISREG(info.st_mode) or getattr(info,'st_file_attributes',0) & 0x400
            or info.st_nlink != 1 or not info.st_ino):
        raise ValueError("Unsafe file, link or reparse point.")
    return f'{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}'


def identity(directory, *, private=False):
    if not isinstance(directory, str) or not directory or any(ord(c)<32 for c in directory):
        raise ValueError("Invalid directory.")
    path = Path(directory)
    if not path.is_absolute() or '..' in path.parts or str(path).startswith(('\\\\', '//')):
        raise ValueError("Use an existing local absolute directory.")
    if os.name == 'nt':
        import ctypes
        if not re.fullmatch(r'[a-zA-Z]:', path.drive) or ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3:
            raise ValueError("Use a local fixed drive.")
    for part in (*reversed(path.parents), path):
        if os.name == 'nt' and (part.name.endswith(('.', ' ')) or ':' in part.name):
            raise ValueError("Unsafe path alias.")
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Links and reparse points are not allowed.")
    if not info.st_ino:
        raise ValueError("Directory identity unavailable.")
    if not private:
        safe_directory(path)
    return f"{info.st_dev}:{info.st_ino}"


def describe(report):
    filename = report["filename"]
    if (not isinstance(filename, str) or not re.fullmatch(r"[\w-][\w .-]{0,119}\.(?:md|txt)", filename, re.I)
            or re.fullmatch(r"(?:con|prn|aux|nul|com\d|lpt\d)", filename.split('.')[0].strip(), re.I)):
        raise ValueError("Unsafe report filename.")
    text = report["text"]
    if not isinstance(text, str) or not text.strip() or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]",text):
        raise ValueError("Invalid text.")
    value = text.encode("utf8")
    digest = hashlib.sha256(value).hexdigest()
    if len(value)!=report["bytes"] or digest!=report["digest"]:
        raise ValueError("Report content changed.")
    directory = report["directory"]
    stamp = identity(directory)
    safe_target(Path(directory) / filename)
    if os.path.lexists(Path(directory) / filename):
        raise FileExistsError("File already exists.")
    return dict(directory=str(Path(directory)), root_id=stamp, filename=filename, digest=digest, bytes=len(value))


@contextmanager
def anchored(path, stamp, *, private=False):
    with ExitStack() as locks:
        if os.name == "nt":
            # Lock each directory against replacement. Open the link itself so
            # a junction cannot be swapped in during handle acquisition.
            import ctypes
            from ctypes import wintypes as wt
            api = ctypes.WinDLL("kernel32",use_last_error=True)
            create = api.CreateFileW
            create.argtypes = [wt.LPCWSTR,wt.DWORD,wt.DWORD,wt.LPVOID,wt.DWORD,wt.DWORD,wt.HANDLE]
            create.restype = wt.HANDLE
            api.CloseHandle.argtypes = [wt.HANDLE]
            for p in (*reversed(path.parents),path):
                h = create(str(p), 0x80, 3, None, 3, 0x02200000, None)
                if h == wt.HANDLE(-1).value:
                    raise ctypes.WinError(ctypes.get_last_error())
                locks.callback(api.CloseHandle,h)
                if getattr(p.lstat(), "st_file_attributes",0) & 0x400:
                    raise ValueError("Unsafe directory.")
            # CREATE_NEW never opens an existing reparse point. Deny replacement
            # and write-sharing on the newly opened file as well.
            def open_new(name, existing=False, writable=True, movable=False):
                import msvcrt
                access = (0xc0000000 if writable else 0x80000000) | (0x10000 if movable else 0)
                h = create(str(path/name), access,
                           0, None, 3 if existing else 1, 0x00200080, None)
                if h == wt.HANDLE(-1).value:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    return msvcrt.open_osfhandle(h, os.O_BINARY|(os.O_RDWR if writable else os.O_RDONLY))
                except OSError:
                    api.CloseHandle(h)
                    raise
        else:
            directory = None
            for part in path.parts:
                directory = os.open(part, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW, dir_fd=directory)
                locks.callback(os.close, directory)
            info = os.fstat(directory)
            if f"{info.st_dev}:{info.st_ino}" != stamp:
                raise ValueError("Directory changed.")
            def open_new(name, existing=False, writable=True, movable=False):
                flags = os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDWR if writable else os.O_RDONLY)
                if not existing:
                    flags |= os.O_CREAT | os.O_EXCL
                return os.open(name, flags, 0o600, dir_fd=directory)
            open_new.dir_fd = directory
        if identity(str(path), private=private) != stamp:
            raise ValueError("Directory changed.")
        yield open_new


def create_report(report, expected, *, authorize=None):
    if describe(report) != expected:
        raise ValueError("The approved report changed.")
    folder = Path(expected['directory'])
    with anchored(folder, expected['root_id']) as opener:
        publish_new(opener, folder, expected, report['text'].encode(),authorize=authorize)


def file_target(tool, args):
    """Parse only plain local file calls. Never reinterpret a sandbox escalation."""
    fields = {'write':{'file_path','content'}, 'edit':{'file_path','old_string','new_string','replace_all'},
              'delete_dispatch_file':{'file_path'}}
    if tool not in fields or not isinstance(args,dict) or set(args)-fields[tool]:
        raise ValueError("Not a scoped write or edit.")
    target = Path(args['file_path'])
    if (not target.is_absolute() or '..' in target.parts or str(target).startswith(('\\\\','//'))
            or not re.fullmatch(r'[\w-][\w .-]{0,159}\.[a-zA-Z0-9]{1,16}',target.name)
            or re.fullmatch(r'(?:con|prn|aux|nul|com\d|lpt\d)',target.name.split('.')[0].strip(),re.I)):
        raise ValueError("Expected a local text file.")
    return target


def snapshot(handle, limit, *, digest_only=False, blobs=None):
    info = os.fstat(handle.fileno())
    file_id = checked_stat(info)
    if limit != UNLIMITED and info.st_size > limit:
        raise ValueError("File exceeds the approved size.")
    handle.seek(0)
    digest = hashlib.sha256()
    identifiers = []
    if blobs is not None:
        # Git worktrees can use either object format. Avoid filters and never
        # send an untrusted worktree pathname back to Git to read its contents.
        header = b'blob %d\0' % info.st_size
        identifiers = [hashlib.sha1(header,usedforsecurity=False),hashlib.sha256(header)]
    decoder = codecs.getincrementaldecoder('utf8')()
    parts = []
    while chunk := handle.read(CHUNK):
        if handle.tell()>info.st_size or not digest_only and b'\0' in chunk:
            raise ValueError("File changed or is not text.")
        if digest_only:
            digest.update(chunk)
            for identifier in identifiers:
                identifier.update(chunk)
        else:
            parts.append(decoder.decode(chunk))
    if handle.tell()!=info.st_size or checked_stat(os.fstat(handle.fileno()))!=file_id:
        raise ValueError("File changed while reading.")
    if digest_only:
        if blobs is not None:
            blobs.extend(identifier.hexdigest() for identifier in identifiers)
        return digest.hexdigest(),file_id
    parts.append(decoder.decode(b'', final=True))
    return ''.join(parts),file_id


def plan_file(tool, args, grant, rules):
    path = file_target(tool,args)
    if (path.parent!=Path(grant['directory']) or path.suffix.lower() not in rules['extensions']
            or identity(str(path.parent))!=grant['root_id']):
        raise ValueError("Target outside the grant.")
    safe_target(path)
    existing = os.path.lexists(path)
    operation = {'edit':'edit','delete_dispatch_file':'delete'}.get(tool,'replace' if existing else 'create')
    if operation not in rules['operations'] or (operation in ('edit','delete') and not existing):
        raise ValueError("File operation not granted.")
    before = file_id = None
    limit = grant['max_bytes']
    if existing:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("Not a regular file.")
        with anchored(path.parent,grant['root_id']) as opener:
            with os.fdopen(opener(path.name,True,False),'rb') as handle:
                if operation=='delete':
                    blobs = []
                    digest,file_id = snapshot(handle,limit,digest_only=True,blobs=blobs)
                    return dict(operation=operation,directory=grant['directory'],root_id=grant['root_id'],
                                filename=path.name,bytes=handle.tell(),digest=digest,file_id=file_id,
                                before_digest=digest,blobs=blobs,
                                permissions=os.fstat(handle.fileno()).st_mode & 0o777 if os.name!='nt' else None)
                before,file_id = snapshot(handle,limit)
    if tool=='edit':
        old,new,all_matches = args['old_string'],args['new_string'],args.get('replace_all',False)
        if not isinstance(old,str) or not old or not isinstance(new,str) or type(all_matches)!=bool:
            raise ValueError("Invalid replacement.")
        count = before.count(old)
        if not count or (count!=1 and not all_matches) or (limit != UNLIMITED and len(before)+count*(len(new)-len(old))>limit):
            raise ValueError("Match or size changed.")
        text = before.replace(old,new)
    else:
        text = args['content']
    if (not isinstance(text,str) or text==before or not text.strip()
            or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]',text)):
        raise ValueError("Invalid or oversized text.")
    raw = text.encode()
    if limit != UNLIMITED and len(raw)>limit:
        raise ValueError("File exceeds the approved size.")
    return dict(operation=operation, directory=grant['directory'], root_id=grant['root_id'], filename=path.name,
                bytes=len(raw), digest=hashlib.sha256(raw).hexdigest(),file_id=file_id,
                before_digest=hashlib.sha256(before.encode()).hexdigest() if existing else None,
                text=text,before=before,**({'swap':uuid.uuid4().hex} if existing else {}))


def describe_file(plan):
    return {k:plan[k] for k in ('operation','directory','root_id','filename','bytes','digest','file_id','before_digest',
                               'workspace','changes','recovery','permissions','swap') if k in plan}


def move_handle(opener, folder, handle, old, new):
    """No-replace rename. Never unlink or overwrite an object by a stale pathname."""
    import ctypes
    key = checked_stat(os.fstat(handle.fileno()))
    if os.name=='nt':
        import msvcrt
        from ctypes import wintypes as wt
        raw = str(folder/new).encode('utf-16-le')
        class Rename(ctypes.Structure):
            _fields_ = [('flags',wt.DWORD),('root',wt.HANDLE),('length',wt.DWORD),
                        ('filename',ctypes.c_ubyte * (len(raw)+2))]
        data = Rename()
        data.length = len(raw)
        data.filename[:len(raw)] = raw
        set_info = ctypes.WinDLL('kernel32',use_last_error=True).SetFileInformationByHandle
        set_info.argtypes = [wt.HANDLE,wt.DWORD,wt.LPVOID,wt.DWORD]
        if not set_info(msvcrt.get_osfhandle(handle.fileno()),3,ctypes.byref(data),ctypes.sizeof(data)):
            raise ctypes.WinError(ctypes.get_last_error())
        return
    directory = opener.dir_fd
    def entry_id(name):
        return checked_stat(os.stat(name,dir_fd=directory,follow_symlinks=False))
    if entry_id(old)!=key:
        raise ValueError("File replaced during approval.")
    api = ctypes.CDLL(None,use_errno=True)
    darwin = sys.platform=='darwin'
    rename = getattr(api,'renameatx_np' if darwin else 'renameat2',None)
    if not rename:
        raise OSError("No atomic no-replace rename support.")
    if rename(directory,os.fsencode(old),directory,os.fsencode(new),4 if darwin else 1):
        code = ctypes.get_errno()
        raise OSError(code,os.strerror(code))
    if entry_id(new)!=key:
        # A concurrent swap raced the atomic rename. Preserve both objects.
        rename(directory,os.fsencode(new),directory,os.fsencode(old),4 if darwin else 1)
        raise ValueError("Concurrent file replacement.")


def discard(opener, handle, name):
    """Called only for fresh, unguessable temporary names."""
    if os.name=='nt':
        import ctypes, msvcrt
        from ctypes import wintypes as wt
        flag = wt.BOOLEAN(1)
        fn = ctypes.WinDLL('kernel32',use_last_error=True).SetFileInformationByHandle
        fn.argtypes = [wt.HANDLE,wt.DWORD,wt.LPVOID,wt.DWORD]
        if not fn(msvcrt.get_osfhandle(handle.fileno()),4,ctypes.byref(flag),ctypes.sizeof(flag)):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        info = os.stat(name,dir_fd=opener.dir_fd,follow_symlinks=False)
        if checked_stat(info)!=checked_stat(os.fstat(handle.fileno())):
            raise ValueError("Temporary file changed.")
        os.unlink(name,dir_fd=opener.dir_fd)


def chunks(source):
    if isinstance(source,bytes):
        view = memoryview(source)
        for start in range(0,len(view),CHUNK):
            yield view[start:start+CHUNK]
    else:
        source.seek(0)
        while part := source.read(CHUNK):
            yield part


def temporary_name(expected, suffix):
    token = expected.get('swap') or uuid.uuid4().hex
    if not re.fullmatch('[a-f0-9]{32}',token):
        raise ValueError("Invalid staging identifier.")
    return '.monitor-'+token+suffix


@contextmanager
def staged(opener, raw, expected):
    name = temporary_name(expected,'.part')
    with os.fdopen(opener(name,movable=True),'w+b',buffering=0) as handle:
        published = False
        try:
            for part in chunks(raw):
                if handle.tell()+len(part)>expected['bytes'] or handle.write(part)!=len(part):
                    raise OSError("Incomplete file write.")
            os.fsync(handle.fileno())
            if snapshot(handle,expected['bytes'],digest_only=True)[0]!=expected['digest']:
                raise OSError("Temporary file verification failed.")
            yield handle,name
            published = True
        finally:
            if not published:
                discard(opener,handle,name)


def publish_new(opener, folder, expected, raw, *, private=False, authorize=None, permissions=None):
    with staged(opener,raw,expected) as (handle,name):
        if identity(str(folder),private=private)!=expected['root_id']:
            raise ValueError("Directory replaced.")
        if permissions is not None and os.name!='nt':
            if type(permissions)!=int or not 0<=permissions<=0o777:
                raise ValueError("Invalid file mode.")
            os.fchmod(handle.fileno(),permissions)
        if authorize:
            authorize()
        move_handle(opener,folder,handle,name,expected['filename'])


def recovery_dir(ref, *, create=False):
    if not re.fullmatch('[a-f0-9]{32}',ref):
        raise ValueError("Unknown recovery object.")
    folder = codex_home()/'monitor-file-recovery'
    if create:
        folder.mkdir(mode=0o700,exist_ok=True)
    return folder,identity(str(folder),private=True)


def preserve(expected, raw):
    folder, stamp = recovery_dir(expected['recovery'], create=True)
    with anchored(folder,stamp,private=True) as opener:
        publish_new(opener,folder,dict(expected,root_id=stamp,filename=expected['recovery']),raw,private=True)


@contextmanager
def _verified_backup(expected, *, movable):
    folder, stamp = recovery_dir(expected['recovery'])
    with anchored(folder,stamp,private=True) as opener:
        with os.fdopen(opener(expected['recovery'],True,False,movable=movable),'rb') as handle:
            if snapshot(handle,expected['bytes'],digest_only=True)[0]!=expected['before_digest']:
                raise ValueError("Recovery copy changed.")
            yield opener, handle


@contextmanager
def backup(expected):
    with _verified_backup(expected, movable=False) as (_, handle):
        yield handle


def prepare_backup_removal(stack, expected):
    """Keep the checked copy open until native deletion succeeds or aborts."""
    try:
        opener, handle = stack.enter_context(_verified_backup(expected, movable=True))
    except FileNotFoundError:
        return None  # Unpublished copy, or retry after interrupted cleanup.
    return lambda: discard(opener, handle, expected['recovery'])


def restore(expected):
    folder = Path(expected['directory'])
    with backup(expected) as original, anchored(folder,expected['root_id']) as opener:
        path = folder/expected['filename']
        safe_target(path)
        if os.path.lexists(path):
            raise FileExistsError("Cannot restore over an existing file.")
        publish_new(opener,folder,expected,original,permissions=expected.get('permissions'))


def verify(expected):
    folder = Path(expected['directory'])
    with anchored(folder,expected['root_id']) as opener:
        path = folder/expected['filename']
        if expected.get('operation')=='delete':
            with backup(expected):
                return not os.path.lexists(path)
        with os.fdopen(opener(path.name,True,False),'rb') as handle:
            return snapshot(handle,expected['bytes'],digest_only=True)[0]==expected['digest']


def recover_swap(expected):
    """Use the durable approval's unique names. Never replace a later file."""
    folder = Path(expected['directory'])
    path = folder/expected['filename']
    if (expected.get('operation') not in ('edit','replace') or not expected.get('swap')
            or file_target('write',{'file_path':str(path)}).parent!=folder):
        raise ValueError("Invalid recovery target.")
    hold = temporary_name(expected,'.original')
    part = temporary_name(expected,'.part')
    with anchored(folder,expected['root_id']) as opener:
        if not os.path.lexists(folder/hold):
            return
        safe_target(path)
        with os.fdopen(opener(hold,True,False,movable=True),'rb') as original:
            if snapshot(original,UNLIMITED,digest_only=True)!=(expected['before_digest'],expected['file_id']):
                raise ValueError("Interrupted file changed.")
            if os.path.lexists(path):
                if os.path.lexists(folder/part):
                    return
                with os.fdopen(opener(path.name,True,False),'rb') as current:
                    if snapshot(current,expected['bytes'],digest_only=True)[0]!=expected['digest']:
                        return
                    discard(opener,original,hold)
                return 'published'
            move_handle(opener,folder,original,hold,path.name)
        try:
            with os.fdopen(opener(part,True,False,movable=True),'rb') as pending:
                if snapshot(pending,expected['bytes'],digest_only=True)[0]==expected['digest']:
                    discard(opener,pending,part)
        except (OSError,ValueError):
            pass  # A missing or modified staging file cannot undo the rollback.
        return 'restored'


def apply_file(plan, expected, *, authorize=None):
    """Stage and verify complete content before changing the approved directory entry."""
    if describe_file(plan)!=expected:
        raise ValueError("File request changed.")
    if expected['operation']!='delete':
        raw = plan['text'].encode()
        if len(raw)!=expected['bytes'] or hashlib.sha256(raw).hexdigest()!=expected['digest']:
            raise ValueError("File request changed.")
    path = Path(expected['directory'])/expected['filename']
    if file_target('write',{'file_path':str(path)}).parent!=Path(expected['directory']):
        raise ValueError("Invalid target.")
    safe_target(path)
    with anchored(path.parent,expected['root_id']) as opener:
        if expected['operation']=='create':
            return publish_new(opener,path.parent,expected,raw,authorize=authorize)
        with os.fdopen(opener(path.name,True,False,movable=True),'rb',buffering=0) as handle:
            if os.name!='nt':
                import fcntl
                fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)

            def check():
                original,file_id = snapshot(handle,UNLIMITED,digest_only=True)
                if (file_id!=expected['file_id'] or original!=expected['before_digest']
                        or expected.get('permissions') is not None and
                           os.fstat(handle.fileno()).st_mode & 0o777 != expected['permissions']
                        or identity(str(path.parent))!=expected['root_id']):
                    raise ValueError("File changed during approval.")

            check()
            hold = temporary_name(expected,'.original')
            if expected['operation']=='delete':
                if expected['digest']!=expected['before_digest'] or os.fstat(handle.fileno()).st_size!=expected['bytes']:
                    raise ValueError("Deletion content changed.")
                preserve(expected,handle)
                check()
                if authorize:
                    authorize()
                move_handle(opener,path.parent,handle,path.name,hold)
            else:
                with staged(opener,raw,expected) as (replacement,name):
                    if os.name!='nt':
                        os.fchmod(replacement.fileno(),stat.S_IMODE(os.fstat(handle.fileno()).st_mode)&0o777)
                    check()
                    if authorize:
                        authorize()
                    move_handle(opener,path.parent,handle,path.name,hold)
                    try:
                        move_handle(opener,path.parent,replacement,name,path.name)
                    except BaseException:
                        move_handle(opener,path.parent,handle,hold,path.name)
                        raise
            discard(opener,handle,hold)
