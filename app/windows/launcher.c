/* NpayConnect.exe: 더블클릭으로 NpayConnect.ps1을 실행한다.
 *
 * 옆에 푼 배포본(app\core.py)이 있으면 그 폴더의 NpayConnect.ps1을, 없으면 이 파일에 든 사본을 새 임시 폴더에 꺼내 실행한다
 * (사본은 배포본을 받아 설치한다). 받기, 설치, 창 열기는 모두 그 스크립트가 한다. 관리자 권한을 쓰지 않는다.
 * C 런타임과 Windows SDK 없이 app/scripts/windows_launcher.py가 NDK의 clang과 lld로 만든다. */
typedef unsigned short WCHAR;
typedef unsigned int DWORD;
typedef unsigned short WORD;
typedef int BOOL;
typedef void *HANDLE;
#define API __declspec(dllimport)
#define INVALID ((HANDLE)(long long)-1)
#define PATH 32768 /* 확장 경로까지 */
#define SCRIPT L"NpayConnect.ps1"

typedef struct {
    DWORD cb;
    WCHAR *reserved, *desktop, *title;
    DWORD x, y, width, height, columns, rows, fill, flags;
    WORD show, reserved_bytes;
    unsigned char *reserved_data;
    HANDLE in, out, err;
} STARTUPINFOW;
typedef struct {
    HANDLE process, thread;
    DWORD process_id, thread_id;
} PROCESS_INFORMATION;
_Static_assert(sizeof(STARTUPINFOW) == 104 && sizeof(PROCESS_INFORMATION) == 24, "x64 layout");

API DWORD GetModuleFileNameW(HANDLE, WCHAR *, DWORD);
API DWORD GetFileAttributesW(const WCHAR *);
API DWORD GetTempPathW(DWORD, WCHAR *);
API DWORD GetSystemDirectoryW(WCHAR *, DWORD);
API DWORD GetCurrentProcessId(void);
API DWORD GetTickCount(void);
API WORD GetUserDefaultUILanguage(void);
API BOOL CreateDirectoryW(const WCHAR *, void *);
API BOOL RemoveDirectoryW(const WCHAR *);
API BOOL DeleteFileW(const WCHAR *);
API HANDLE CreateFileW(const WCHAR *, DWORD, DWORD, void *, DWORD, DWORD, HANDLE);
API BOOL WriteFile(HANDLE, const void *, DWORD, DWORD *, void *);
API BOOL CloseHandle(HANDLE);
API HANDLE FindResourceW(HANDLE, const WCHAR *, const WCHAR *);
API HANDLE LoadResource(HANDLE, HANDLE);
API void *LockResource(HANDLE);
API DWORD SizeofResource(HANDLE, HANDLE);
API BOOL CreateProcessW(const WCHAR *, WCHAR *, void *, void *, BOOL, DWORD, void *, const WCHAR *, STARTUPINFOW *, PROCESS_INFORMATION *);
API DWORD WaitForSingleObject(HANDLE, DWORD);
API BOOL GetExitCodeProcess(HANDLE, DWORD *);
API void ExitProcess(DWORD);
API int MessageBoxW(HANDLE, const WCHAR *, const WCHAR *, DWORD);

static WCHAR folder[PATH], script[PATH], probe[PATH], shell[PATH], command[PATH];

/* to의 at번째부터 text를 붙이고 새 길이를 돌려준다. 자리가 모자라면 0. */
static DWORD add(WCHAR *to, DWORD at, const WCHAR *text) {
    while (*text) {
        if (at + 1 >= PATH) return 0;
        to[at++] = *text++;
    }
    to[at] = 0;
    return at;
}

static DWORD join(WCHAR *to, const WCHAR *a, const WCHAR *b) {
    DWORD at = add(to, 0, a);
    return at ? add(to, at, b) : 0;
}

static void number(WCHAR *to, DWORD value) {
    int at = 8;
    to[at] = 0;
    while (at) {
        to[--at] = L"0123456789abcdef"[value & 15];
        value >>= 4;
    }
}

static BOOL exists(const WCHAR *path) { return GetFileAttributesW(path) != 0xFFFFFFFF; }

static void fail(const WCHAR *ko, const WCHAR *en) {
    BOOL korean = (GetUserDefaultUILanguage() & 0x3FF) == 0x12;
    MessageBoxW(0, korean ? ko : en, L"Connect One UI", 0x10);
}

/* 이 실행 파일이 푼 배포본 안에 있으면 그 폴더의 스크립트를 script에 적는다. */
static BOOL beside(void) {
    DWORD at = GetModuleFileNameW(0, folder, PATH);
    if (!at || at >= PATH) return 0;
    while (at && folder[at - 1] != L'\\') at--;
    folder[at] = 0;
    return at && join(probe, folder, L"app\\core.py") && exists(probe) && join(script, folder, SCRIPT) && exists(script);
}

/* 안에 든 스크립트를 새 임시 폴더에 꺼내 script에 적는다. 있던 폴더는 쓰지 않는다(CreateDirectory가 실패한다). */
static BOOL unpack(void) {
    WCHAR name[9];
    HANDLE found = FindResourceW(0, (const WCHAR *)1, (const WCHAR *)10), file;
    const void *data = found ? LockResource(LoadResource(0, found)) : 0;
    DWORD size = found ? SizeofResource(0, found) : 0, written = 0, at = GetTempPathW(PATH, folder);
    BOOL ok;
    if (!data || !size || !at || at >= PATH) return 0;
    if (!(at = add(folder, at, L"connect-oneui-"))) return 0;
    number(name, GetCurrentProcessId());
    if (!(at = add(folder, at, name))) return 0;
    number(name, GetTickCount());
    if (!(at = add(folder, at, name)) || !CreateDirectoryW(folder, 0)) return 0;
    if (!add(folder, at, L"\\") || !join(script, folder, SCRIPT)) return 0;
    file = CreateFileW(script, 0x40000000, 0, 0, 1, 0x80, 0);
    if (file == INVALID) return 0;
    ok = WriteFile(file, data, size, &written, 0) && written == size;
    CloseHandle(file);
    return ok;
}

static BOOL command_line(void) {
    DWORD at = GetSystemDirectoryW(shell, PATH);
    if (!at || at >= PATH || !add(shell, at, L"\\WindowsPowerShell\\v1.0\\powershell.exe")) return 0;
    at = add(command, 0, L"\"");
    if (at) at = add(command, at, shell);
    if (at) at = add(command, at, L"\" -NoProfile -ExecutionPolicy Bypass -File \"");
    if (at) at = add(command, at, script);
    return at && add(command, at, L"\"");
}

void start(void) {
    static STARTUPINFOW info;
    static PROCESS_INFORMATION child;
    DWORD code = 1;
    BOOL inside = beside(), ran = 0;
    info.cb = sizeof info;
    if ((inside || unpack()) && command_line() && CreateProcessW(shell, command, 0, 0, 0, 0, 0, 0, &info, &child)) {
        ran = 1;
        WaitForSingleObject(child.process, 0xFFFFFFFF);
        GetExitCodeProcess(child.process, &code);
    }
    if (!inside && script[0]) { /* 꺼낸 것만 지운다 */
        DeleteFileW(script);
        RemoveDirectoryW(folder);
    }
    if (!ran)
        fail(L"PowerShell로 설치 도우미를 열지 못했어요. 릴리즈의 connect-oneui.zip을 받아 풀고 NpayConnect.ps1을 PowerShell로 실행해 주세요.",
             L"Could not start the setup with PowerShell. Download connect-oneui.zip from the release, unpack it, and run NpayConnect.ps1 with PowerShell.");
    else if (code) /* 이 창을 닫을 때까지 콘솔의 글이 남는다 */
        fail(L"설치 도우미를 열지 못했어요. 까닭은 뒤의 검은 창에 있어요.", L"The setup could not be opened. The reason is in the console window behind this message.");
    ExitProcess(code);
}
