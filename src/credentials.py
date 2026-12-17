"""Profile- and origin-scoped OS credentials, never serialized into settings."""
import ctypes
from ctypes import wintypes
import hashlib
import sys
from urllib.parse import urlsplit


class WindowsCredential(ctypes.Structure):
    _fields_ = [('flags', wintypes.DWORD), ('kind', wintypes.DWORD), ('target', wintypes.LPWSTR),
                ('comment', wintypes.LPWSTR), ('modified', wintypes.FILETIME), ('size', wintypes.DWORD),
                ('blob', ctypes.POINTER(ctypes.c_ubyte)), ('persist', wintypes.DWORD),
                ('attribute_count', wintypes.DWORD), ('attributes', ctypes.c_void_p),
                ('alias', wintypes.LPWSTR), ('user', wintypes.LPWSTR)]


class Vault:
    def __init__(self, profile_path):
        self.scope = hashlib.sha256(str(profile_path).encode('utf-8')).hexdigest()

    def target(self, profile):
        url = urlsplit(profile['base_url'])
        identity = profile['id'] + '|' + url.scheme.lower() + '://' + url.netloc.lower()
        return 'AnkiMarkdownSync/' + self.scope + '/' + hashlib.sha256(identity.encode()).hexdigest()

    def read(self, profile):
        target = self.target(profile)
        if sys.platform != 'win32':
            try:
                import keyring
                return keyring.get_password('AnkiMarkdownSync', target) or ''
            except ImportError:
                raise OSError('当前系统需要可用的 keyring 系统凭证库。') from None
        library = ctypes.WinDLL('advapi32', use_last_error=True)
        pointer = ctypes.POINTER(WindowsCredential)()
        library.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     ctypes.POINTER(ctypes.POINTER(WindowsCredential))]
        library.CredReadW.restype = wintypes.BOOL
        library.CredFree.argtypes = [ctypes.c_void_p]
        if not library.CredReadW(target, 1, 0, ctypes.byref(pointer)):
            if ctypes.get_last_error() == 1168:
                return ''
            raise OSError('无法读取系统凭证库。')
        try:
            return ctypes.string_at(pointer.contents.blob, pointer.contents.size).decode('utf-8')
        finally:
            library.CredFree(pointer)

    def write(self, profile, key):
        target = self.target(profile)
        if sys.platform != 'win32':
            try:
                import keyring
                if key:
                    keyring.set_password('AnkiMarkdownSync', target, key)
                elif keyring.get_password('AnkiMarkdownSync', target):
                    keyring.delete_password('AnkiMarkdownSync', target)
                return
            except ImportError:
                raise OSError('当前系统需要可用的 keyring 系统凭证库。') from None
        library = ctypes.WinDLL('advapi32', use_last_error=True)
        if not key:
            library.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
            if not library.CredDeleteW(target, 1, 0) and ctypes.get_last_error() != 1168:
                raise OSError('无法删除系统凭证。')
            return
        encoded = key.encode('utf-8')
        data = (ctypes.c_ubyte * len(encoded)).from_buffer_copy(encoded)
        item = WindowsCredential(kind=1, target=target, size=len(encoded), blob=data, persist=2, user='AnkiMarkdownSync')
        library.CredWriteW.argtypes = [ctypes.POINTER(WindowsCredential), wintypes.DWORD]
        library.CredWriteW.restype = wintypes.BOOL
        if not library.CredWriteW(ctypes.byref(item), 0):
            raise OSError('无法保存系统凭证。')
        if self.read(profile) != key:
            raise OSError('系统凭证保存校验失败。')
