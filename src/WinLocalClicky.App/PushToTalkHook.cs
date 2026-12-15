using System.Runtime.InteropServices;

namespace WinLocalClicky.App;

public sealed class PushToTalkHook : IDisposable
{
    private const int WhKeyboardLl = 13;
    private const int WmKeyDown = 0x0100;
    private const int WmKeyUp = 0x0101;
    private const int WmSysKeyDown = 0x0104;
    private const int WmSysKeyUp = 0x0105;
    private const int VkF8 = 0x77;
    private const int VkF9 = 0x78;

    private readonly LowLevelKeyboardProc _proc;
    private IntPtr _hookId;
    private bool _isPressed;

    public event EventHandler? Pressed;
    public event EventHandler? Released;
    public event EventHandler? ToggleAlwaysOnRequested;

    public PushToTalkHook()
    {
        _proc = HookCallback;
        _hookId = SetWindowsHookEx(WhKeyboardLl, _proc, GetModuleHandle(null), 0);
        if (_hookId == IntPtr.Zero)
        {
            throw new InvalidOperationException("Failed to install push-to-talk keyboard hook.");
        }
    }

    private IntPtr HookCallback(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0)
        {
            var message = wParam.ToInt32();
            var vkCode = Marshal.ReadInt32(lParam);
            var isDown = message is WmKeyDown or WmSysKeyDown;
            var isUp = message is WmKeyUp or WmSysKeyUp;

            if (isDown && vkCode == VkF9)
            {
                ToggleAlwaysOnRequested?.Invoke(this, EventArgs.Empty);
                return 1;
            }

            if (isDown && !_isPressed && vkCode == VkF8)
            {
                _isPressed = true;
                Pressed?.Invoke(this, EventArgs.Empty);
                return 1;
            }
            else if (_isPressed && isUp && vkCode == VkF8)
            {
                _isPressed = false;
                Released?.Invoke(this, EventArgs.Empty);
                return 1;
            }
            else if (_isPressed && vkCode == VkF8)
            {
                return 1;
            }
        }

        return CallNextHookEx(_hookId, nCode, wParam, lParam);
    }

    public void Dispose()
    {
        if (_hookId != IntPtr.Zero)
        {
            UnhookWindowsHookEx(_hookId);
            _hookId = IntPtr.Zero;
        }
    }

    private delegate IntPtr LowLevelKeyboardProc(int nCode, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr SetWindowsHookEx(int idHook, LowLevelKeyboardProc lpfn, IntPtr hMod, uint dwThreadId);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UnhookWindowsHookEx(IntPtr hhk);

    [DllImport("user32.dll")]
    private static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);

    [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
    private static extern IntPtr GetModuleHandle(string? lpModuleName);
}
