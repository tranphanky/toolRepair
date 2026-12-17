# ⚡ WinAutoFix AI

**WinAutoFix AI** là ứng dụng desktop chạy ngầm siêu nhẹ trên khay hệ thống Windows (System Tray), tự động giám sát, chẩn đoán chuyên sâu bằng **Gemini 2.5 Flash (Text & Vision)** và tự động can thiệp sửa lỗi Windows / Máy in / Mạng chỉ với **1 cú click**.

---

## ✨ Tính năng chính

1. **System Tray Menu 1-Click** (`pystray` + `Pillow`):
   - **⚡ Quét & Sửa lỗi nhanh (1-Click Auto-Fix):** Kiểm tra & xử lý đồng loạt Print Spooler, Mạng/DNS, Event Viewer (15 phút gần nhất), dọn file tạm và tiến trình treo.
   - **🤖 AI Chụp & Sửa lỗi đang hiện trên màn hình:** Chụp ảnh cửa sổ lỗi đang mở, thu thập ngữ cảnh nhẹ (tiến trình + 5 lỗi Event Viewer mới nhất), gửi Gemini 2.5 Flash phân tích JSON chuẩn và tự động chạy phương án an toàn.
   - **🖨️ Sửa lỗi Máy in chuyên sâu (Printer Doctor):** Tự dừng Spooler, xóa sạch file lệnh in kẹt trong `C:\Windows\System32\spool\PRINTERS\*`, kiểm tra cổng `USB001`/`WSD`/`TCP-IP` đưa máy in Offline/Paused về Online, nhận diện lỗi phần cứng (như **Canon LBP2900 `E100 0000 - Laser scanner unit error`**, kẹt giấy, hết mực) để hủy lệnh in kẹt và hiện Popup hướng dẫn thao tác vật lý bằng tiếng Việt.
   - **🛠️ Sửa lỗi Hệ thống & File (Windows/Network):** Chạy ẩn (không nháy cửa sổ đen) `sfc /scannow`, `DISM /Online /Cleanup-Image /RestoreHealth`, Reset mạng/DNS (`ipconfig /flushdns`, `netsh winsock reset`, `netsh int ip reset`), dọn `%TEMP%`/`C:\Windows\Temp`/`Prefetch`, khởi động lại `explorer.exe`.
   - **📊 Bảng điều khiển (Dashboard):** Giao diện `CustomTkinter` hiện đại 100% tiếng Việt, xem nhật ký `logs/autofix.log`, cấu hình API Key mã hóa cục bộ bằng **Windows DPAPI**, bật/tắt Tự khởi động cùng Windows (Registry `HKCU\...\Run`).

2. **Cơ chế An toàn 3 lớp (Safety Guardrails):**
   - **Tự động chạy ngay (`SAFE_AUTO`):** Chỉ các lệnh đã kiểm duyệt an toàn (restart service Spooler/DNS, flush DNS, xóa spooler/temp, SFC/DISM, restart Explorer).
   - **Hộp thoại xác nhận 2 bước (`REQUIRES_CONFIRMATION`):** Bắt buộc tích xác nhận bước 1 + bấm xác nhận bước 2 đối với lệnh sửa Registry, xóa file ngoài thư mục cho phép hoặc dừng tiến trình khác.
   - **Chặn tuyệt đối (`BLOCKED`):** Cấm hoàn toàn các lệnh phá hủy (`format`, `diskpart`, `bcdedit`, `Remove-Item -Recurse C:\`, `Invoke-Expression`, `-EncodedCommand`, v.v.).
   - Mọi hành động đều ghi log tại `logs/autofix.log` theo định dạng `dd/MM/yyyy HH:mm:ss`.

---

## 📁 Cấu trúc thư mục dự án

```text
toolRepair/
├── main.py                  # Điểm khởi chạy (UAC, Single-Instance, Tk mainloop, điều phối)
├── tray_manager.py          # Biểu tượng & Menu System Tray 1-Click (pystray + Pillow)
├── config.json              # Cấu hình mặc định (API Key lưu dạng mã hóa DPAPI)
├── requirements.txt         # Danh sách thư viện Python
├── build.bat                # Script PyInstaller đóng gói thành 1 file WinAutoFixAI.exe
├── assets/
│   ├── app.ico              # Icon đa độ phân giải cho Windows & .exe
│   ├── app.png              # Ảnh biểu tượng ứng dụng
│   ├── app.manifest         # Manifest yêu cầu quyền Admin (UAC) & DPI PerMonitorV2
│   └── generate_icon.py     # Script tạo lại icon nếu muốn tùy biến
├── core/
│   ├── logger.py            # Ghi log chuẩn dd/MM/yyyy HH:mm:ss vào logs/autofix.log
│   ├── config_manager.py    # Quản lý config.json, mã hóa DPAPI & Registry tự khởi động
│   ├── system_utils.py      # Nâng quyền UAC, chạy PowerShell/CMD ẩn hoàn toàn, chụp màn hình
│   ├── safety.py            # Safety Guardrails 3 lớp (SAFE_AUTO / CONFIRM / BLOCKED)
│   ├── deep_diagnostics.py  # Quét sâu song song 10 phân hệ (~2-4s), điểm sức khỏe & tự sửa mục tiêu
│   ├── office_apps_fix.py   # Sửa file Excel/Word/PowerPoint hỏng (OOXML/Zone.Identifier) & bộ Office
│   ├── enterprise_fix.py    # Gỡ Proxy chết, Windows Update, Âm thanh/Driver, LAN/SMB, Restore Point, HTML Report
│   ├── printer_fix.py       # Module Printer Doctor & nhận diện lỗi phần cứng máy in
│   ├── system_fix.py        # Module Event Viewer, SFC/DISM, Mạng, Temp, CPU/RAM >90%
│   ├── ai_engine.py         # Module AI Vision + Prompt nhập trước + Đính kèm file (đa model auto-failover)
│   ├── model_manager.py     # Danh mục Gemini/Gemma, đồng bộ API thực tế, theo dõi RPM/RPD & auto-failover
│   └── monitor.py           # Tiến trình giám sát ngầm siêu nhẹ
├── ui/
│   ├── theme.py             # Bảng màu Dark/Light & font Segoe UI chuẩn tiếng Việt
│   ├── dialogs.py           # Popup kết quả chẩn đoán, Tiến trình & Xác nhận an toàn 2 bước
│   └── dashboard.py         # Bảng điều khiển CustomTkinter (Tổng quan, Công cụ, Log, Cài đặt)
└── tests/
    └── test_core.py         # Bộ unit test tự động cho Safety, Printer Doctor, AI Parser, Config
```

---

## 🚀 Hướng dẫn chạy thử trên Windows

### 1. Yêu cầu môi trường
- Windows 10 / Windows 11 (64-bit)
- Python **3.11+**

### 2. Cài đặt thư viện
Mở **Command Prompt** hoặc **PowerShell** tại thư mục dự án và chạy:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Khởi chạy ứng dụng
- Chạy ngầm ở khay hệ thống (tự xin quyền Admin UAC):
  ```bash
  python main.py
  ```
- Chạy và mở sẵn Bảng điều khiển (Dashboard):
  ```bash
  python main.py --dashboard
  ```
- *(Tùy chọn)* Chạy không hiện nhắc UAC lúc thử nghiệm:
  ```bash
  python main.py --dashboard --no-uac
  ```

> Khi chạy, hãy nhìn góc dưới bên phải thanh Taskbar (khay hệ thống — có thể bấm mũi tên `^`), chuột phải vào biểu tượng **khiên xanh có tia sét** của **WinAutoFix AI** để thao tác 1-Click.

---

## 🔑 Hướng dẫn lấy & nhập Gemini API Key

1. Truy cập Google AI Studio: **https://aistudio.google.com/apikey** và đăng nhập tài khoản Google.
2. Nhấn **Create API Key** và sao chép khóa (bắt đầu bằng `AIza...`).
3. Chuột phải vào icon **WinAutoFix AI** ở khay hệ thống → chọn **📊 Mở Bảng điều khiển (Dashboard)**.
4. Chuyển sang mục **⚙️ Cài đặt & AI Key**.
5. Dán khóa vào ô **Gemini API Key**, nhấn **🔌 Kiểm tra kết nối AI** để xác nhận kết nối thành công tới `gemini-2.5-flash`, sau đó nhấn **💾 Lưu API Key**.
   - API Key sẽ được tự động mã hóa cục bộ bằng **Windows DPAPI** gắn với tài khoản Windows của bạn (không bao giờ lưu dạng văn bản thuần trong `config.json`).

---

## 📦 Đóng gói thành 1 file `.exe` duy nhất

Chỉ cần bấm đúp hoặc chạy file **`build.bat`** trong cửa sổ Command Prompt (đã cài `requirements.txt`):

```bat
build.bat
```

Sau 1–2 phút, file thực thi duy nhất sẽ nằm tại **`dist\WinAutoFixAI.exe`**:
- Nhúng sẵn icon `assets\app.ico`.
- Ẩn hoàn toàn cửa sổ đen console (`--noconsole`).
- Tích hợp sẵn Manifest yêu cầu quyền **Administrator (UAC)** & hỗ trợ hiển thị sắc nét DPI cao (`PerMonitorV2`).
- Có thể bật **"Tự khởi động cùng Windows"** ngay trong mục **Cài đặt** của Dashboard.
