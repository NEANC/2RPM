use image::{DynamicImage, ImageFormat};

use std::io::Cursor;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};

use std::time::Duration;

/// 从标题精确匹配的窗口捕获 PNG，并编码为请求格式。
pub fn capture_window(title: &str, format: &str) -> Result<Vec<u8>, String> {
    #[cfg(windows)]
    {
        windows_capture::capture(title, format)
    }
    #[cfg(not(windows))]
    {
        let _ = (title, format);
        Err("窗口截图仅支持 Windows".into())
    }
}

/// 列出当前可见且具有标题的顶层窗口。
pub fn list_windows() -> Vec<String> {
    #[cfg(windows)]
    {
        windows_capture::list_titles()
    }
    #[cfg(not(windows))]
    {
        Vec::new()
    }
}

/// 捕获 ADB 屏幕图像并按请求格式编码。
pub fn capture_adb(serial: &str, format: &str) -> Result<Vec<u8>, String> {
    if serial.trim().is_empty() || serial.chars().any(char::is_whitespace) {
        return Err("ADB 序列号无效".into());
    }
    let png = read_adb_png("127.0.0.1:5037".parse().unwrap(), serial)?;
    encode(&png, format)
}

/// 从已运行的 ADB Server 获取屏幕 PNG，不启动外部进程或服务。
fn read_adb_png(address: SocketAddr, serial: &str) -> Result<Vec<u8>, String> {
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_secs(5))
        .map_err(|_| "无法连接已有本机 ADB Server".to_string())?;
    stream
        .set_read_timeout(Some(Duration::from_secs(5)))
        .map_err(|_| "ADB 连接失败".to_string())?;
    stream
        .set_write_timeout(Some(Duration::from_secs(5)))
        .map_err(|_| "ADB 连接失败".to_string())?;
    adb_request(&mut stream, &format!("host:transport:{serial}"))?;
    adb_request(&mut stream, "exec:screencap -p")?;
    let mut png = Vec::new();
    let mut buffer = [0u8; 32768];
    loop {
        let count = stream
            .read(&mut buffer)
            .map_err(|_| "ADB 截图响应读取失败".to_string())?;
        if count == 0 {
            break;
        }
        if png.len() + count > 64 * 1024 * 1024 {
            return Err("ADB 截图响应超限".into());
        }
        png.extend_from_slice(&buffer[..count]);
    }
    Ok(png)
}

/// 发送 ADB 长度前缀命令并核对 OKAY 状态。
fn adb_request(stream: &mut TcpStream, request: &str) -> Result<(), String> {
    if request.len() > 0xffff {
        return Err("ADB 命令过长".into());
    }
    write!(stream, "{:04x}{request}", request.len()).map_err(|_| "ADB 命令发送失败".to_string())?;
    stream.flush().map_err(|_| "ADB 命令发送失败".to_string())?;
    let mut status = [0u8; 4];
    stream
        .read_exact(&mut status)
        .map_err(|_| "ADB 协议响应无效".to_string())?;
    match &status {
        b"OKAY" => Ok(()),
        b"FAIL" => Err("ADB 设备通信失败".into()),
        _ => Err("ADB 协议响应无效".into()),
    }
}

/// 解码 PNG 并输出 png、jpeg 或 webp 数据。
pub fn encode(png: &[u8], format: &str) -> Result<Vec<u8>, String> {
    let image = image::load_from_memory_with_format(png, ImageFormat::Png)
        .map_err(|_| "图像数据无效".to_string())?;
    let mut output = Cursor::new(Vec::new());
    let (converted, codec) = match format {
        "png" => (image, ImageFormat::Png),
        "jpeg" | "jpg" => (DynamicImage::ImageRgb8(image.to_rgb8()), ImageFormat::Jpeg),
        "webp" => (image, ImageFormat::WebP),
        _ => return Err("不支持的图像格式".into()),
    };
    converted
        .write_to(&mut output, codec)
        .map_err(|_| "图像编码失败".to_string())?;
    Ok(output.into_inner())
}

#[cfg(windows)]
mod windows_capture {
    use super::{ImageFormat, encode};
    use std::mem::{size_of, zeroed};
    use windows_sys::Win32::Foundation::{BOOL, HWND, LPARAM, RECT};
    use windows_sys::Win32::Graphics::Gdi::{
        BI_RGB, BITMAPINFO, BITMAPINFOHEADER, CreateCompatibleDC, CreateDIBSection, DIB_RGB_COLORS,
        DeleteDC, DeleteObject, GetWindowDC, ReleaseDC, SelectObject,
    };
    use windows_sys::Win32::Storage::Xps::PrintWindow;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetWindowRect, GetWindowTextLengthW, GetWindowTextW, IsWindowVisible,
    };

    /// Collect visible top-level windows and their exact Unicode titles.
    unsafe extern "system" fn collect(hwnd: HWND, data: LPARAM) -> BOOL {
        unsafe {
            if IsWindowVisible(hwnd) == 0 {
                return 1;
            }
            let len = GetWindowTextLengthW(hwnd);
            if len <= 0 {
                return 1;
            }
            let mut text = vec![0u16; len as usize + 1];
            let copied = GetWindowTextW(hwnd, text.as_mut_ptr(), text.len() as i32);
            if copied > 0 {
                let windows = &mut *(data as *mut Vec<(HWND, String)>);
                windows.push((hwnd, String::from_utf16_lossy(&text[..copied as usize])));
            }
            1
        }
    }

    /// 列出可见顶层窗口的非空标题。
    pub(super) fn list_titles() -> Vec<String> {
        let mut windows: Vec<(HWND, String)> = Vec::new();
        unsafe {
            EnumWindows(Some(collect), &mut windows as *mut _ as LPARAM);
        }
        windows.into_iter().map(|(_, title)| title).collect()
    }

    /// Capture a titled window with PrintWindow into a top-down 32-bit DIB.
    pub(super) fn capture(title: &str, format: &str) -> Result<Vec<u8>, String> {
        let mut windows: Vec<(HWND, String)> = Vec::new();
        unsafe {
            EnumWindows(Some(collect), &mut windows as *mut _ as LPARAM);
        }
        let matches: Vec<_> = windows
            .into_iter()
            .filter(|(_, name)| name == title)
            .collect();
        if matches.len() != 1 {
            return Err("窗口标题未匹配到唯一窗口".into());
        }
        unsafe {
            let hwnd = matches[0].0;
            let mut rect: RECT = zeroed();
            if GetWindowRect(hwnd, &mut rect) == 0 {
                return Err("读取窗口尺寸失败".into());
            }
            let width = rect.right - rect.left;
            let height = rect.bottom - rect.top;
            if width <= 0 || height <= 0 || (width as u64) * (height as u64) > 89_478_485 {
                return Err("窗口尺寸无效".into());
            }
            let source_dc = GetWindowDC(hwnd);
            if source_dc.is_null() {
                return Err("获取窗口设备上下文失败".into());
            }
            let memory_dc = CreateCompatibleDC(source_dc);
            let mut info: BITMAPINFO = zeroed();
            info.bmiHeader = BITMAPINFOHEADER {
                biSize: size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: width,
                biHeight: -height,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB,
                ..zeroed()
            };
            let mut bits = std::ptr::null_mut();
            let bitmap = CreateDIBSection(
                source_dc,
                &info,
                DIB_RGB_COLORS,
                &mut bits,
                std::ptr::null_mut(),
                0,
            );
            if memory_dc.is_null() || bitmap.is_null() || bits.is_null() {
                if !bitmap.is_null() {
                    DeleteObject(bitmap);
                }
                if !memory_dc.is_null() {
                    DeleteDC(memory_dc);
                }
                ReleaseDC(hwnd, source_dc);
                return Err("创建窗口截图缓冲区失败".into());
            }
            let old = SelectObject(memory_dc, bitmap);
            let ok = PrintWindow(hwnd, memory_dc, 2);
            let mut bgra = vec![0u8; width as usize * height as usize * 4];
            std::ptr::copy_nonoverlapping(bits as *const u8, bgra.as_mut_ptr(), bgra.len());
            SelectObject(memory_dc, old);
            DeleteObject(bitmap);
            DeleteDC(memory_dc);
            ReleaseDC(hwnd, source_dc);
            if ok == 0 {
                return Err("窗口渲染失败".into());
            }
            let mut rgb = Vec::with_capacity(width as usize * height as usize * 3);
            for pixel in bgra.as_chunks::<4>().0 {
                rgb.extend_from_slice(&[pixel[2], pixel[1], pixel[0]]);
            }
            let image = image::RgbImage::from_raw(width as u32, height as u32, rgb)
                .ok_or("窗口图像无效")?;
            let mut png = std::io::Cursor::new(Vec::new());
            image::DynamicImage::ImageRgb8(image)
                .write_to(&mut png, ImageFormat::Png)
                .map_err(|_| "窗口图像编码失败")?;
            encode(&png.into_inner(), format)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{ImageBuffer, Rgb};
    use std::net::TcpListener;

    /// 读取受控本地 ADB fixture 的一条长度前缀命令。
    fn read_fixture_request(stream: &mut std::net::TcpStream) -> String {
        let mut header = [0u8; 4];
        stream.read_exact(&mut header).unwrap();
        let length = usize::from_str_radix(std::str::from_utf8(&header).unwrap(), 16).unwrap();
        let mut request = vec![0; length];
        stream.read_exact(&mut request).unwrap();
        String::from_utf8(request).unwrap()
    }

    /// 构造本地一像素 PNG，测试不会访问设备或网络。
    fn sample_png() -> Vec<u8> {
        let image = ImageBuffer::from_pixel(2, 2, Rgb([20, 40, 60]));
        let mut cursor = Cursor::new(Vec::new());
        DynamicImage::ImageRgb8(image)
            .write_to(&mut cursor, ImageFormat::Png)
            .unwrap();
        cursor.into_inner()
    }

    /// 覆盖支持格式编码及不支持格式拒绝。
    #[test]
    fn encodes_supported_formats() {
        let png = sample_png();
        assert_eq!(&encode(&png, "png").unwrap()[..8], b"\x89PNG\r\n\x1a\n");
        assert!(encode(&png, "jpeg").unwrap().starts_with(&[0xff, 0xd8]));
        assert!(encode(&png, "webp").unwrap().starts_with(b"RIFF"));
        assert!(encode(&png, "raw").is_err());
    }

    /// 通过本机假 ADB Server 检查协议请求，不访问已连接设备或外部服务。
    #[test]
    fn adb_reads_png_from_local_server() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let png = sample_png();
        let expected = png.clone();
        let server = std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            assert_eq!(
                read_fixture_request(&mut socket),
                "host:transport:fixture-serial"
            );
            socket.write_all(b"OKAY").unwrap();
            assert_eq!(read_fixture_request(&mut socket), "exec:screencap -p");
            socket.write_all(b"OKAY").unwrap();
            socket.write_all(&png).unwrap();
        });
        let received = read_adb_png(address, "fixture-serial").unwrap();
        server.join().unwrap();
        assert_eq!(received, expected);
    }
}
