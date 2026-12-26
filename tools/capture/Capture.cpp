// 单次工作桌面取景。经继承的匿名管道只读一个请求，只写所选窗口客户区。
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <dwmapi.h>
#include <wtsapi32.h>
#include <d3d11.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <cstdint>
#include <vector>

namespace capture = winrt::Windows::Graphics::Capture;
namespace dx = winrt::Windows::Graphics::DirectX;
using Access = Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess;
using Pixels = std::vector<BYTE>;

enum Result { Ok = 0, Invalid = 2, Unavailable = 3, Moved = 4 };

// 固定协议。没有窗口标题、目标路径、模型参数或命令行中的用户数据。
struct Request {
    char magic[4];
    DWORD session, pid, mode;
    UINT64 window, created;
    RECT client;
    DWORD agent, guest;
    GUID vmid;
};
static_assert(sizeof(Request) == 72);

// 限制中间缓冲大小。先转到 64 位再相减，拒绝错误坐标及溢出。
bool bounded(RECT r) {
    auto width = INT64(r.right) - r.left, height = INT64(r.bottom) - r.top;
    return width >= 8 && height >= 8 && width <= 16384 && height <= 16384 && width * height <= 32000000;
}

// 不猜边缘尺寸。只在内容尺寸与系统提供的唯一窗口边界相符时才换算客户区。
RECT area(RECT client, RECT dwm, RECT outer, INT32 width, INT32 height) {
    RECT result{};
    bool found = false;
    for (auto full : {dwm, outer}) {
        if (!bounded(full) || full.right - full.left != width || full.bottom - full.top != height)
            continue;
        if (!bounded(client) || client.left < full.left || client.top < full.top ||
                client.right > full.right || client.bottom > full.bottom)
            throw Moved;
        RECT local{client.left - full.left, client.top - full.top,
                   client.right - full.left, client.bottom - full.top};
        if (found && !EqualRect(&local, &result)) throw Moved;
        result = local;
        found = true;
    }
    if (!found) throw Moved;
    return result;
}

// 只读固定长度的数值。管道配对仍由两端维护，辅助进程不能以自身运行位置替代配对。
template <typename T>
T sessionValue(DWORD session, WTS_INFO_CLASS key) {
    LPWSTR data = nullptr;
    DWORD n = 0;
    if (!WTSQuerySessionInformationW(WTS_CURRENT_SERVER_HANDLE, session, key, &data, &n) || !data)
        throw Invalid;
    T value{};
    if (n == sizeof(value)) memcpy(&value, data, n);
    WTSFreeMemory(data);
    if (n != sizeof(value)) throw Invalid;
    return value;
}

// 角色、控制台与 VMId 必须一致。仅有自报的来宾标志不足以允许本地控制台。
bool role(const Request& q, DWORD console) {
    if (!q.session || q.session == MAXDWORD || !console || console == MAXDWORD) return false;
    const GUID empty{};
    return q.guest == 1 ? q.session == console && q.vmid != empty :
           q.guest == 0 && q.session != console && q.vmid == empty;
}

// 将系统字符串与管道传来的固定 16 字节标识比较，不解析任意 COM 名称。
bool sameGuest(const GUID& vmid, const wchar_t* value, DWORD n) {
    wchar_t canonical[39]{};
    if (StringFromGUID2(vmid, canonical, 39) != 39) return false;
    if (n == 39 && !value[38]) return CompareStringOrdinal(canonical, 38, value, 38, TRUE) == CSTR_EQUAL;
    return n == 37 && !value[36] && CompareStringOrdinal(canonical + 1, 36, value, 36, TRUE) == CSTR_EQUAL;
}

// 再次从系统 64 位 KVP 视图读取本机身份，不使用环境变量、启动参数或用户配置代替。
void guestIdentity(const GUID& vmid) {
    wchar_t value[39]{};
    DWORD n = sizeof(value);
    if (RegGetValueW(HKEY_LOCAL_MACHINE, L"SOFTWARE\\Microsoft\\Virtual Machine\\Guest\\Parameters",
            L"VirtualMachineId", RRF_RT_REG_SZ | RRF_SUBKEY_WOW6464KEY, nullptr, value, &n) != ERROR_SUCCESS ||
            n % sizeof(wchar_t) != 0 || !sameGuest(vmid, value, n / sizeof(wchar_t))) throw Invalid;
}

// 匿名管道两头都由同一个工作端建立。持有其进程对象直到回传，防止 PID 复用。
winrt::handle sender(const Request& q, HANDLE input, HANDLE output) {
    DWORD writer = 0, reader = 0, session = 0;
    if (!q.agent || q.agent == q.pid || q.agent == GetCurrentProcessId() ||
            !GetNamedPipeClientProcessId(input, &writer) || !GetNamedPipeServerProcessId(output, &reader) ||
            writer != q.agent || reader != q.agent) throw Invalid;
    winrt::handle owner(OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, q.agent));
    if (!owner || WaitForSingleObject(owner.get(), 0) != WAIT_TIMEOUT ||
            !ProcessIdToSessionId(q.agent, &session) || session != q.session) throw Invalid;
    return owner;
}

// 与工作端一样核对活跃状态。主端仍须独立确认子会话亲缘或虚拟机的内核连接。
void sessions(const Request& q) {
    DWORD child = 0, me = 0, console = WTSGetActiveConsoleSessionId();
    if (!role(q, console) || !ProcessIdToSessionId(GetCurrentProcessId(), &me) || me != q.session ||
            sessionValue<WTS_CONNECTSTATE_CLASS>(me, WTSConnectState) != WTSActive) throw Invalid;
    if (q.guest) {
        if (sessionValue<USHORT>(me, WTSClientProtocolType) != 0) throw Invalid;
        guestIdentity(q.vmid);
        return;
    }
    if (sessionValue<WTS_CONNECTSTATE_CLASS>(console, WTSConnectState) != WTSActive) throw Invalid;
    SetLastError(0);
    if (!WTSGetChildSessionId(&child) && (GetLastError() != ERROR_NOT_FOUND || child != MAXDWORD))
        throw Invalid;
    if (child != me && (child != MAXDWORD || sessionValue<USHORT>(me, WTSClientProtocolType) != 2))
        throw Invalid;
}

// 子会话和来宾都要验证前台窗口、进程寿命、桌面和原客户区。禁止子控件和所属弹窗。
HWND validate(const Request& q) {
    sessions(q);
    DWORD pid = 0, target = 0, hidden = 0, affinity = 0;
    HWND h = reinterpret_cast<HWND>(q.window);
    if (!q.pid || !h || !bounded(q.client) || GetForegroundWindow() != h || !IsWindowVisible(h) || IsIconic(h) ||
            !IsWindowEnabled(h) || GetAncestor(h, GA_ROOT) != h || GetWindow(h, GW_OWNER) ||
            !GetWindowThreadProcessId(h, &pid) || pid != q.pid || !ProcessIdToSessionId(pid, &target) ||
            target != q.session || FAILED(DwmGetWindowAttribute(h, DWMWA_CLOAKED, &hidden, sizeof(hidden))) || hidden)
        throw Invalid;
    // 普通非分层窗口可能不支持查询。声明保护的窗口一律不取图。
    if (GetWindowDisplayAffinity(h, &affinity) ? affinity != WDA_NONE :
            (GetWindowLongW(h, GWL_EXSTYLE) & WS_EX_LAYERED) != 0) throw Invalid;
    winrt::handle process(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
    FILETIME created{}, exit{}, kernel{}, user{};
    if (!process || !GetProcessTimes(process.get(), &created, &exit, &kernel, &user) ||
            ((UINT64(created.dwHighDateTime) << 32) | created.dwLowDateTime) != q.created)
        throw Invalid;
    POINT origin{};
    RECT bounds{};
    if (!GetClientRect(h, &bounds) || !ClientToScreen(h, &origin) ||
            !OffsetRect(&bounds, origin.x, origin.y) || !EqualRect(&bounds, &q.client))
        throw Moved;
    return h;
}

// PrintWindow 可能阻塞。只在本次短命子进程持有 GDI 资源，不读取桌面 DC 的像素。
Pixels print(const Request& q) {
    HWND h = validate(q);
    LONG width = q.client.right - q.client.left, height = q.client.bottom - q.client.top;
    BITMAPINFO info{};
    info.bmiHeader.biSize = sizeof(info.bmiHeader);
    info.bmiHeader.biWidth = width;
    info.bmiHeader.biHeight = -height;
    info.bmiHeader.biPlanes = 1;
    info.bmiHeader.biBitCount = 32;
    Pixels result(static_cast<size_t>(width) * height * 4);
    HDC dc = CreateCompatibleDC(nullptr);
    if (!dc) throw Unavailable;
    void* buf = nullptr;
    auto bitmap = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &buf, nullptr, 0);
    auto previous = bitmap ? SelectObject(dc, bitmap) : nullptr;
    bool ok = buf && previous && PrintWindow(h, dc, PW_CLIENTONLY | PW_RENDERFULLCONTENT) && GdiFlush();
    if (ok) memcpy(result.data(), buf, result.size());
    if (previous) SelectObject(dc, previous);
    if (bitmap) DeleteObject(bitmap);
    DeleteDC(dc);
    if (!ok) throw Unavailable;
    return result;
}

// 把 GPU 纹理中的客户区单独复制到可读缓冲，标题栏及相邻区域不回传。
Pixels copy(ID3D11Device* device, ID3D11DeviceContext* context, ID3D11Texture2D* texture, RECT box) {
    D3D11_TEXTURE2D_DESC desc{};
    texture->GetDesc(&desc);
    if (desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM || desc.Width < UINT(box.right) ||
            desc.Height < UINT(box.bottom) || desc.SampleDesc.Count != 1) throw Unavailable;
    desc.Width = UINT(box.right - box.left);
    desc.Height = UINT(box.bottom - box.top);
    desc.BindFlags = desc.MiscFlags = 0;
    desc.ArraySize = desc.MipLevels = 1;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    winrt::com_ptr<ID3D11Texture2D> staging;
    winrt::check_hresult(device->CreateTexture2D(&desc, nullptr, staging.put()));
    D3D11_BOX source{UINT(box.left), UINT(box.top), 0, UINT(box.right), UINT(box.bottom), 1};
    context->CopySubresourceRegion(staging.get(), 0, 0, 0, 0, texture, 0, &source);
    size_t stride = size_t(desc.Width) * 4;
    Pixels result(stride * desc.Height);
    D3D11_MAPPED_SUBRESOURCE mapped{};
    winrt::check_hresult(context->Map(staging.get(), 0, D3D11_MAP_READ, 0, &mapped));
    bool valid = mapped.RowPitch >= stride && mapped.pData;
    if (valid) {
        for (size_t y = 0; y < desc.Height; ++y)
            memcpy(result.data() + y * stride, static_cast<BYTE*>(mapped.pData) + y * mapped.RowPitch, stride);
    }
    context->Unmap(staging.get(), 0);
    if (!valid) throw Unavailable;
    return result;
}

// WGC 的 SystemRelativeTime 与 QPC 同源，拒绝本次采样开始前的旧帧。
INT64 now() {
    LARGE_INTEGER ticks{}, hz{};
    if (!QueryPerformanceCounter(&ticks) || !QueryPerformanceFrequency(&hz) || hz.QuadPart <= 0)
        throw Unavailable;
    return INT64(ticks.QuadPart * (10000000.0 / hz.QuadPart));
}

// 只请求指定 HWND，禁用鼠标图像和附属窗口，保留系统采集指示。无整屏或其它窗口来源。
Pixels graphics(const Request& q) {
    winrt::init_apartment(winrt::apartment_type::multi_threaded);
    if (!capture::GraphicsCaptureSession::IsSupported()) throw Unavailable;
    winrt::com_ptr<ID3D11Device> device;
    winrt::com_ptr<ID3D11DeviceContext> context;
    // 远程桌面不一定暴露硬件适配器。软件光栅化仍使用同一 WGC 窗口项。
    auto create = [&](D3D_DRIVER_TYPE type) {
        return D3D11CreateDevice(nullptr, type, nullptr, D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0,
            D3D11_SDK_VERSION, device.put(), nullptr, context.put());
    };
    if (FAILED(create(D3D_DRIVER_TYPE_HARDWARE)))
        winrt::check_hresult(create(D3D_DRIVER_TYPE_WARP));
    auto dxgi = device.as<IDXGIDevice>();
    winrt::com_ptr<::IInspectable> wrapper;
    winrt::check_hresult(CreateDirect3D11DeviceFromDXGIDevice(dxgi.get(), wrapper.put()));
    auto native = wrapper.as<dx::Direct3D11::IDirect3DDevice>();
    auto factory = winrt::get_activation_factory<capture::GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
    HWND h = validate(q);
    capture::GraphicsCaptureItem item{nullptr};
    winrt::check_hresult(factory->CreateForWindow(h, winrt::guid_of<capture::GraphicsCaptureItem>(),
        winrt::put_abi(item)));
    auto size = item.Size();
    if (!bounded({0, 0, size.Width, size.Height})) throw Unavailable;
    auto pool = capture::Direct3D11CaptureFramePool::CreateFreeThreaded(native,
        dx::DirectXPixelFormat::B8G8R8A8UIntNormalized, 1, size);
    auto session = pool.CreateCaptureSession(item);
    session.IsCursorCaptureEnabled(false);
    if (session.IsCursorCaptureEnabled()) throw Unavailable;
    if (auto opts = session.try_as<capture::IGraphicsCaptureSession6>()) {
        opts.IncludeSecondaryWindows(false);
        if (opts.IncludeSecondaryWindows()) throw Unavailable;
    }
    RECT dwm{}, outer{};
    validate(q);
    if (!GetWindowRect(h, &outer) ||
            FAILED(DwmGetWindowAttribute(h, DWMWA_EXTENDED_FRAME_BOUNDS, &dwm, sizeof(dwm)))) throw Moved;
    RECT box = area(q.client, dwm, outer, size.Width, size.Height);
    auto since = now();
    session.StartCapture();
    while (now() - since < 6500000) {
        auto frame = pool.TryGetNextFrame();
        if (!frame) { Sleep(4); continue; }
        auto stamp = frame.SystemRelativeTime().count();
        if (stamp < since) { frame.Close(); continue; }
        auto content = frame.ContentSize();
        if (stamp > now() || content.Width != size.Width || content.Height != size.Height) throw Moved;
        auto access = frame.Surface().as<Access>();
        winrt::com_ptr<ID3D11Texture2D> texture;
        winrt::check_hresult(access->GetInterface(IID_PPV_ARGS(texture.put())));
        auto pixels = copy(device.get(), context.get(), texture.get(), box);
        frame.Close();
        session.Close();
        pool.Close();
        RECT updated{}, border{};
        if (!GetWindowRect(h, &updated) || !EqualRect(&outer, &updated) ||
                FAILED(DwmGetWindowAttribute(h, DWMWA_EXTENDED_FRAME_BOUNDS, &border, sizeof(border))) ||
                !EqualRect(&dwm, &border)) throw Moved;
        return pixels;
    }
    throw Unavailable;
}

// 只验证合成坐标与身份，不创建窗口、枚举系统或启动采集。
int test() {
    Request q{};
    q.session = 6;
    if (!role(q, 2) || role(q, 6) || role(q, MAXDWORD)) return 1;
    q.guest = 1;
    if (role(q, 6) || role(q, 2)) return 1;
    q.vmid = {0x1a2b3c4d, 0x00ab, 0x01ab, {0x23, 0xcd, 0xee, 0, 1, 2, 3, 4}};
    if (!role(q, 6) || role(q, 2) ||
            !sameGuest(q.vmid, L"1a2b3c4d-00ab-01ab-23cd-ee0001020304", 37) ||
            !sameGuest(q.vmid, L"{1A2B3C4D-00AB-01AB-23CD-EE0001020304}", 39) ||
            sameGuest(q.vmid, L"1a2b3c4d-00ab-01ab-23cd-ee0001020305", 37) ||
            sameGuest(q.vmid, L"1a2b3c4d-00ab-01ab-23cd-ee0001020304", 33)) return 1;
    q.guest = 0;
    if (role(q, 2)) return 1;
    RECT client{-1260, 50, -40, 920}, frame{-1280, 10, -20, 940}, outer{-1288, 2, -12, 948};
    RECT box = area(client, frame, outer, 1260, 930);
    if (box.left != 20 || box.top != 40 || box.right != 1240 || box.bottom != 910) return 1;
    if (bounded({LONG_MIN, 0, LONG_MAX, 100}) || bounded({0, 0, 10000, 5000})) return 1;
    for (RECT other : {RECT{-1279, 10, -19, 940}, RECT{-1000, 30, 260, 960}}) {
        try { area(client, frame, other, 1260, 930); return 1; }
        catch (Result error) { if (error != Moved) return 1; }
    }
    return 0;
}

// 父进程意外退出也不留下被目标阻塞的采集进程。
DWORD WINAPI deadline(void*) {
    Sleep(3000);
    TerminateProcess(GetCurrentProcess(), Unavailable);
    return 0;
}

int wmain(int argc, wchar_t** argv) {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    try {
        if (argc == 2 && !wcscmp(argv[1], L"--self-test")) return test();
        if (argc != 1) return Invalid;
        HANDLE input = GetStdHandle(STD_INPUT_HANDLE), output = GetStdHandle(STD_OUTPUT_HANDLE);
        if (GetFileType(input) != FILE_TYPE_PIPE || GetFileType(output) != FILE_TYPE_PIPE) return Invalid;
        winrt::handle watchdog(CreateThread(nullptr, 0, deadline, nullptr, 0, nullptr));
        if (!watchdog || !SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
            return Invalid;
        DWORD n = 0;
        Request q{};
        BYTE extra{};
        if (!ReadFile(input, &q, sizeof(q), &n, nullptr) || n != sizeof(q) || memcmp(q.magic, "NTW2", 4) ||
                q.mode > 1 || ReadFile(input, &extra, 1, &n, nullptr) || GetLastError() != ERROR_BROKEN_PIPE)
            return Invalid;
        auto owner = sender(q, input, output);
        if (q.mode) validate(q);
        auto pixels = q.mode ? graphics(q) : print(q);
        validate(q);
        if (WaitForSingleObject(owner.get(), 0) != WAIT_TIMEOUT ||
                !WriteFile(output, pixels.data(), DWORD(pixels.size()), &n, nullptr) || n != pixels.size())
            return Invalid;
        return Ok;
    } catch (Result error) { return error; }
    catch (...) { return Unavailable; }
}
