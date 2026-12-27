/* Original test application. It creates one ordinary window and writes no data. */
#define UNICODE
#include <windows.h>

static LRESULT CALLBACK handle_event(HWND hwnd, UINT event, WPARAM w, LPARAM l) {
    if (event == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, event, w, l);
}

int WINAPI WinMain(HINSTANCE instance, HINSTANCE previous, LPSTR args, int show) {
    WNDCLASSW wc = {0};
    wc.lpfnWndProc = handle_event;
    wc.hInstance = instance;
    wc.hCursor = LoadCursorW(NULL, IDC_ARROW);
    wc.hbrBackground = (HBRUSH)(COLOR_WINDOW + 1);
    wc.lpszClassName = L"MingCompatFixture";
    if (!RegisterClassW(&wc)) return 2;
    HWND window = CreateWindowW(wc.lpszClassName, L"Ming QA 27 Windows Sample",
                                 WS_OVERLAPPEDWINDOW, 50, 60, 520, 260,
                                 NULL, NULL, instance, NULL);
    if (!window) return 3;
    CreateWindowW(L"STATIC", L"Local test app. Close this window to finish.",
                  WS_VISIBLE | WS_CHILD, 24, 30, 460, 42, window, NULL, instance, NULL);
    ShowWindow(window, SW_SHOW);
    MSG message;
    while (GetMessageW(&message, NULL, 0, 0) > 0) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    return 0;
}
