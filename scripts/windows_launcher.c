// Run the bundled CLI inside this process. No shell, PATH lookup or Python installation.
#define WIN32_LEAN_AND_MEAN
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0a00
#endif
#include <windows.h>
#include <string.h>
#include <wchar.h>

typedef int(__cdecl *python_main)(int, wchar_t **);

int wmain(int argc, wchar_t **argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    if (argc < 1 || argc > 256 ||
        !SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS))
        return 2;

    wchar_t module[32768], executable[32768];
    DWORD size = GetModuleFileNameW(NULL, module, ARRAYSIZE(module));
    if (!size || size >= ARRAYSIZE(module)) return 2;
    wmemcpy(executable, module, (size_t)size + 1);
    wchar_t *name = wcsrchr(module, L'\\');
    if (!name) return 2;
    ++name;
    size_t available = ARRAYSIZE(module) - (size_t)(name - module);

#ifdef SHIWEN_SERVER
    const wchar_t extensions[] = L"runtime";
    const wchar_t library[] = L"runtime\\python314.dll";
#define SHIWEN_ENTRY L"shiwen_portable"
#else
    const wchar_t extensions[] = L"packages\\pywin32_system32";
    const wchar_t library[] = L"python314.dll";
#define SHIWEN_ENTRY L"shiwen.client.entry"
#endif
    if (available < ARRAYSIZE(extensions) || available < ARRAYSIZE(library)) return 2;
    wmemcpy(name, extensions, ARRAYSIZE(extensions));
    if (!AddDllDirectory(module)) return 2;
    wmemcpy(name, library, ARRAYSIZE(library));
    HMODULE runtime = LoadLibraryExW(module, NULL,
        LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!runtime) return 2;
    FARPROC address = GetProcAddress(runtime, "Py_Main");
    if (!address) return 2;
    python_main run;
    _Static_assert(sizeof(address) == sizeof(run), "Incompatible Windows ABI");
    memcpy(&run, &address, sizeof(run));

    // The fixed module name ends option parsing before any user-supplied argument.
    wchar_t *args[264] = {
        executable, L"-I", L"-B", L"-X", L"utf8", L"-m", SHIWEN_ENTRY
    };
    for (int i = 1; i < argc; ++i) args[i + 6] = argv[i];
    return run(argc + 6, args);
}
