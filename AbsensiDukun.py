import streamlit as st
import pandas as pd
import cv2
import numpy as np
import sqlite3
from datetime import datetime, time
from io import BytesIO
from PIL import Image
import math
import pytz
import json
import urllib.request
import urllib.parse

# Proteksi impor untuk streamlit-js-eval
try:
    from streamlit_js_eval import get_geolocation
    JS_EVAL_AVAILABLE = True
except ImportError:
    JS_EVAL_AVAILABLE = False

# Definisi Zona Waktu Asia/Jakarta (WIB)
TZ_WIB = pytz.timezone('Asia/Jakarta')

# ====================================================
# 1. KONFIGURASI HALAMAN & CUSTOM CSS STYLING
# ====================================================
st.set_page_config(
    page_title="Sistem Absensi Pintar - Mess Dukun",
    page_icon="🏢",
    layout="centered",
    initial_sidebar_state="collapsed"
)

st.markdown("""
    <style>
    .stApp {
        background-color: #f8fafc;
    }
    h1 {
        color: #1e293b;
        font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif;
        font-weight: 700;
        letter-spacing: -0.5px;
    }
    .stButton>button {
        border-radius: 8px;
        font-weight: 600;
        transition: all 0.2s ease-in-out;
    }
    div[data-testid="stDataFrame"] {
        border-radius: 10px;
        overflow: hidden;
        border: 1px solid #e2e8f0;
        box-shadow: 0 1px 3px 0 rgba(0, 0, 0, 0.1);
    }
    </style>
""", unsafe_allow_html=True)

# ====================================================
# 2. KONFIGURASI DATA KANTOR, GOOGLE SCRIPT & DATABASE
# ====================================================
KODE_QR_SAH = "KANTOR_UTAMA_SECRET_KEY_2026"

# TEMPEL URL WEB APP GOOGLE APPS SCRIPT ANDA DI SINI:
GOOGLE_SCRIPT_URL = "https://script.google.com/macros/s/AKfycbyh-Q0PsHlJ_owdTytwoG6fHWTh_y_fj-2w_w1J5DkRU-cKw0xUPv0d0QPgYipEPQOfeQ/exec"

# Samakan dengan SECRET_TOKEN di Google Apps Script (biarkan kosong jika tidak dipakai)
GOOGLE_SCRIPT_TOKEN = "Icux191184"

# Koordinat Kantor Terbaru
KANTOR_LATITUDE = -6.983120          
KANTOR_LONGITUDE = 112.489525
RADIUS_MAKSIMAL_METER = 150

# Batas Jam Masuk Tepat Waktu (Jam 08:00:00)
BATAS_JAM_MASUK = time(8, 0, 0)

# Data Karyawan Terdaftar Terbaru
KARYAWAN_DATA = {
    "05001908": "Lila Aditya Perdana",
    "05002370": "Hendra",
    "05002376": "Dian Candra Wijaya",
    "05002729": "Angga Setia Permana",
    "05002934": "Arif Yuliadi",
    "05003750": "Septian Chandra",
    "05003758": "Alfian Nurhuda",
    "05004639": "Budi Setyawan",
    "05004711": "Khoirul Rijal",
    "05005032": "Maxbafasya Aditya Wibowo",
    "05005331": "Dwi Nor Fais",
    "05007005": "Rachmad Dani",
    "05007150": "Lurico Umar Raffsanjani",
    "05007173": "Diska Akbar Hermanto",
    "05007712": "Nur Nuhammad Khoirul Firmansyah",
    "05008111": "Mohammad Holidi"
}

DB_NAME = "absen_master.db"

if 'counter_reset' not in st.session_state:
    st.session_state['counter_reset'] = 0

# ====================================================
# 3. SISTEM DATABASE (SQLITE) & BACKUP/RESTORE GOOGLE SHEETS
# ====================================================
def inisialisasi_database():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS absensi (
            tanggal TEXT,
            id_karyawan TEXT,
            nama TEXT,
            waktu_presensi TEXT,
            koordinat_gps TEXT,
            latitude REAL,
            longitude REAL,
            jarak_dari_kantor REAL,
            status TEXT,
            device_info TEXT
        )
    """)

    cursor.execute("PRAGMA table_info(absensi)")
    kolom = [kol[1] for kol in cursor.fetchall()]
    if "device_info" not in kolom:
        cursor.execute("ALTER TABLE absensi ADD COLUMN device_info TEXT")
        conn.commit()

    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_absen_unique 
        ON absensi(tanggal, id_karyawan)
    """)
    conn.commit()
    conn.close()

inisialisasi_database()

def kirim_ke_google_sheets(payload_dict):
    if not GOOGLE_SCRIPT_URL or "GANTI_DENGAN_ID" in GOOGLE_SCRIPT_URL:
        return False
    try:
        body_payload = dict(payload_dict)
        if GOOGLE_SCRIPT_TOKEN:
            body_payload["token"] = GOOGLE_SCRIPT_TOKEN

        data_bytes = json.dumps(body_payload).encode('utf-8')
        req = urllib.request.Request(
            GOOGLE_SCRIPT_URL,
            data=data_bytes,
            headers={'Content-Type': 'application/json'},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            res_body = response.read().decode('utf-8')
            res_json = json.loads(res_body)
            return res_json.get("status") in ("success", "duplicate")
    except Exception:
        return False

def restore_dari_google_sheets():
    """Menarik data dari Google Apps Script (doGet) dan memasukkannya ke SQLite."""
    if not GOOGLE_SCRIPT_URL or "GANTI_DENGAN_ID" in GOOGLE_SCRIPT_URL:
        return False, "URL Google Apps Script belum diatur.", 0, 0

    try:
        params = {}
        if GOOGLE_SCRIPT_TOKEN:
            params["token"] = GOOGLE_SCRIPT_TOKEN

        url = GOOGLE_SCRIPT_URL
        if params:
            url = f"{GOOGLE_SCRIPT_URL}?{urllib.parse.urlencode(params)}"

        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=15) as response:
            raw_body = response.read().decode("utf-8")
            payload = json.loads(raw_body)

        if payload.get("status") != "success":
            err_msg = payload.get("message", "Respons tidak valid dari Google Apps Script.")
            return False, f"Gagal mengambil data: {err_msg}", 0, 0

        records = payload.get("records", [])
        if not records:
            return True, "Tidak ada data di Google Spreadsheet untuk di-restore.", 0, 0

        conn = sqlite3.connect(DB_NAME)
        cursor = conn.cursor()

        diinsert = 0
        dilewati = 0

        for item in records:
            tanggal = str(item.get("tanggal", "")).strip()
            emp_id = str(item.get("id_karyawan", "")).strip()
            nama = str(item.get("nama", "")).strip()
            waktu_str = str(item.get("waktu_presensi", "")).strip()
            koordinat_str = str(item.get("koordinat_gps", "")).strip()
            status = str(item.get("status", "")).strip()
            device_info = str(item.get("device_info", "")).strip()

            if not tanggal or not emp_id:
                dilewati += 1
                continue

            try:
                lat = float(item.get("latitude", 0.0) or 0.0)
            except (ValueError, TypeError):
                lat = 0.0

            try:
                lon = float(item.get("longitude", 0.0) or 0.0)
            except (ValueError, TypeError):
                lon = 0.0

            try:
                jarak = float(item.get("jarak_dari_kantor", item.get("jarak", 0.0)) or 0.0)
            except (ValueError, TypeError):
                jarak = 0.0

            cursor.execute("""
                INSERT OR IGNORE INTO absensi
                (tanggal, id_karyawan, nama, waktu_presensi, koordinat_gps, latitude, longitude, jarak_dari_kantor, status, device_info)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (tanggal, emp_id, nama, waktu_str, koordinat_str, lat, lon, jarak, status, device_info))

            if cursor.rowcount > 0:
                diinsert += 1
            else:
                dilewati += 1

        conn.commit()
        conn.close()

        return True, f"Restore selesai: {diinsert} data baru ditambahkan, {dilewati} data duplikat/kosong dilewati.", diinsert, dilewati

    except Exception as e:
        return False, f"Terjadi kesalahan saat restore: {e}", 0, 0

def muat_data_absen():
    conn = sqlite3.connect(DB_NAME)
    try:
        df = pd.read_sql_query("""
            SELECT tanggal AS Tanggal, id_karyawan AS ID, nama AS Nama, 
                   waktu_presensi AS [Waktu Presensi], koordinat_gps AS [Koordinat GPS], 
                   latitude AS Latitude, longitude AS Longitude, 
                   jarak_dari_kantor AS [Jarak (meter)], status AS Status,
                   device_info AS [Perangkat HP/Browser]
            FROM absensi
            ORDER BY waktu_presensi DESC
        """, conn)
    except Exception:
        df = pd.DataFrame(columns=[
            "Tanggal", "ID", "Nama", "Waktu Presensi", "Koordinat GPS",
            "Latitude", "Longitude", "Jarak (meter)", "Status", "Perangkat HP/Browser"
        ])
    conn.close()
    return df

def simpan_absen(tanggal, emp_id, nama, waktu_str, koordinat_str, lat, lon, jarak, status, device_info):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO absensi 
            (tanggal, id_karyawan, nama, waktu_presensi, koordinat_gps, latitude, longitude, jarak_dari_kantor, status, device_info)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (tanggal, emp_id, nama, waktu_str, koordinat_str, lat, lon, jarak, status, device_info))
        conn.commit()

        # Kirim backup otomatis ke Google Sheets setelah tersimpan di SQLite
        payload_gsheet = {
            "tanggal": tanggal,
            "id_karyawan": emp_id,
            "nama": nama,
            "waktu_presensi": waktu_str,
            "koordinat_gps": koordinat_str,
            "latitude": lat,
            "longitude": lon,
            "jarak": round(jarak, 2),
            "status": status,
            "device_info": device_info
        }
        gsheet_ok = kirim_ke_google_sheets(payload_gsheet)
        return True, gsheet_ok
    except sqlite3.IntegrityError:
        return False, False
    finally:
        conn.close()

# ====================================================
# 4. FUNGSI BANTU
# ====================================================
def hitung_jarak_meter(lat1, lon1, lat2, lon2):
    R = 6371000
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi/2)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(delta_lambda/2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
    return R * c

def proses_gambar_untuk_qr(bytes_data):
    img = Image.open(BytesIO(bytes_data))
    img_np = np.array(img)

    if len(img_np.shape) == 3:
        if img_np.shape[2] == 4:
            img_np = cv2.cvtColor(img_np, cv2.COLOR_RGBA2BGR)
        else:
            img_np = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)
    else:
        img_np = cv2.cvtColor(img_np, cv2.COLOR_GRAY2BGR)

    h, w = img_np.shape[:2]
    if max(h, w) > 1200:
        scale = 1200 / max(h, w)
        img_np = cv2.resize(img_np, None, fx=scale, fy=scale)

    versions = [img_np]
    gray = cv2.cvtColor(img_np, cv2.COLOR_BGR2GRAY)
    versions.append(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR))
    thresh = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 11, 2)
    versions.append(cv2.cvtColor(thresh, cv2.COLOR_GRAY2BGR))
    return versions

def scan_qr_code(bytes_data):
    detector = cv2.QRCodeDetector()
    for img in proses_gambar_untuk_qr(bytes_data):
        data, _, _ = detector.detectAndDecode(img)
        if data:
            return data
    return None

def parsing_device_info(ua_string):
    if not ua_string:
        return "Perangkat Tidak Terdeteksi"

    ua_lower = ua_string.lower()
    os_name = "Desktop / PC"
    browser_name = "Browser Lain"

    if "iphone" in ua_lower:
        os_name = "iOS (iPhone)"
    elif "ipad" in ua_lower:
        os_name = "iOS (iPad)"
    elif "android" in ua_lower:
        os_name = "Android"
    elif "windows" in ua_lower:
        os_name = "Windows"
    elif "macintosh" in ua_lower or "mac os" in ua_lower:
        os_name = "MacOS"
    elif "linux" in ua_lower:
        os_name = "Linux"

    if "edg" in ua_lower:
        browser_name = "Edge"
    elif "chrome" in ua_lower and "chromium" not in ua_lower:
        browser_name = "Chrome"
    elif "safari" in ua_lower and "chrome" not in ua_lower:
        browser_name = "Safari"
    elif "firefox" in ua_lower:
        browser_name = "Firefox"
    elif "whatsapp" in ua_lower:
        browser_name = "WhatsApp Browser"

    return f"{os_name} - {browser_name}"

def to_excel(df):
    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Master Absensi')
    return output.getvalue()

# ====================================================
# 5. HEADER & TAMPILAN UTAMA (UI MODERN)
# ====================================================
st.markdown("<h1 style='text-align: center; margin-bottom: 5px;'>Absensi Karyawan Gresik Kota</h1>", unsafe_allow_html=True)
st.markdown("<p style='text-align: center; color: #64748b; margin-bottom: 30px;'>Sistem Verifikasi Kehadiran Berbasis Geofencing & QR Code Terpadu</p>", unsafe_allow_html=True)

# Tampilkan Notifikasi Sukses/Gagal dari Session State setelah rerun
if 'notifikasi_sukses' in st.session_state:
    st.balloons()
    st.success(st.session_state.pop('notifikasi_sukses'))
elif 'notifikasi_peringatan' in st.session_state:
    st.warning(st.session_state.pop('notifikasi_peringatan'))

if not JS_EVAL_AVAILABLE:
    st.error("Library `streamlit-js-eval` belum terinstall di requirements.txt!")
    st.stop()

user_agent_header = ""
try:
    if hasattr(st, "context") and hasattr(st.context, "headers"):
        user_agent_header = st.context.headers.get("User-Agent", "")
except Exception:
    pass

with st.expander("📍 Informasi Radius & Lokasi Kantor"):
    col_exp1, col_exp2 = st.columns(2)
    with col_exp1:
        st.markdown(f"**Koordinat Pusat:**\n`{KANTOR_LATITUDE}, {KANTOR_LONGITUDE}`")
    with col_exp2:
        st.markdown(f"**Batas Maksimal Radius:**\n`{RADIUS_MAKSIMAL_METER} meter`\n\n**Batas Jam Masuk:** `08:00 WIB`")

st.markdown("### 👤 Identitas Karyawan")
emp_id = st.selectbox(
    "Pilih Profil ID Karyawan Anda",
    list(KARYAWAN_DATA.keys()),
    format_func=lambda x: f"{x} — {KARYAWAN_DATA[x]}"
)

st.write("")
st.markdown("### 1️⃣ Verifikasi Lokasi GPS")
st.info("💡 Pastikan GPS perangkat Anda aktif dan berikan izin akses lokasi (*Allow*) pada browser.")

loc = get_geolocation()

if loc and isinstance(loc, dict) and loc.get("coords"):
    st.session_state['user_lat'] = loc["coords"]["latitude"]
    st.session_state['user_lon'] = loc["coords"]["longitude"]
    st.session_state['gps_accuracy'] = loc["coords"].get("accuracy")
else:
    st.warning("⏳ Menunggu sinyal koordinat GPS dari perangkat Anda...")
    st.session_state['boleh_scan'] = False

if 'user_lat' in st.session_state and 'user_lon' in st.session_state:
    user_lat = st.session_state['user_lat']
    user_lon = st.session_state['user_lon']
    jarak = hitung_jarak_meter(user_lat, user_lon, KANTOR_LATITUDE, KANTOR_LONGITUDE)
    dalam_radius = jarak <= RADIUS_MAKSIMAL_METER

    m1, m2 = st.columns(2)
    with m1:
        st.metric(label="📍 Jarak Anda ke Kantor", value=f"{jarak:.1f} meter")
    with m2:
        st.metric(label="🎯 Batas Maksimal", value=f"{RADIUS_MAKSIMAL_METER} meter")

    if dalam_radius:
        st.success("✅ **Lokasi Valid!** Anda berada di dalam wilayah jangkauan operasional kantor.")
        st.session_state['boleh_scan'] = True
    else:
        st.error(f"❌ **Lokasi Ditolak!** Jarak Anda ({jarak:.1f} m) berada di luar batas operasional kantor ({RADIUS_MAKSIMAL_METER} m).")
        st.session_state['boleh_scan'] = False

# ====================================================
# 6. PEMINDAIAN QR CODE (VALIDASI WAKTU & STATUS)
# ====================================================
if st.session_state.get('boleh_scan', False):
    st.markdown("---")
    st.markdown("### 2️⃣ Pindai QR Code Kantor")

    dynamic_camera_key = f"kamera_absen_{st.session_state['counter_reset']}"
    picture = st.camera_input("Arahkan kamera ke QR Code Resmi Kantor", key=dynamic_camera_key)

    if picture is not None:
        bytes_data = picture.getvalue()
        st.image(bytes_data, caption="Pratinjau Foto Presensi", width=280)

        with st.spinner("Memproses enkripsi, pemindaian QR, dan sinkronisasi cloud..."):
            data_qr = scan_qr_code(bytes_data)

        if data_qr == KODE_QR_SAH:
            waktu_sekarang = datetime.now(TZ_WIB)
            hari_ini = waktu_sekarang.strftime("%Y-%m-%d")
            waktu_str = waktu_sekarang.strftime("%Y-%m-%d %H:%M:%S")
            koordinat_str = f"{user_lat:.6f},{user_lon:.6f}"
            nama_karyawan = KARYAWAN_DATA[emp_id]

            info_perangkat = parsing_device_info(user_agent_header)

            # Logika Pengecekan Jam Masuk (08:00 WIB)
            waktu_presensi_jam = waktu_sekarang.time()

            if waktu_presensi_jam <= BATAS_JAM_MASUK:
                status_teks = "Terima Kasih Telah Datang Tepat Waktu"
            else:
                status_teks = "Terlambat"

            # Simpan ke Database SQLite & Backup ke Google Sheets
            berhasil, gsheet_terkirim = simpan_absen(
                hari_ini, emp_id, nama_karyawan, waktu_str,
                koordinat_str, user_lat, user_lon, jarak, status_teks, info_perangkat
            )

            if berhasil:
                info_backup = "☁️ *Backup Google Sheets: Berhasil*" if gsheet_terkirim else "⚠️ *Backup Google Sheets: Gagal/URL Belum Diatur (Tersimpan Lokal)*"

                if waktu_presensi_jam <= BATAS_JAM_MASUK:
                    st.session_state['notifikasi_sukses'] = f"🎉 **Terima Kasih Telah Datang Tepat Waktu!**\nAbsensi **{nama_karyawan}** berhasil dicatat pada pukul {waktu_sekarang.strftime('%H:%M:%S')} WIB.\n\n{info_backup}"
                else:
                    st.session_state['notifikasi_peringatan'] = f"⚠️ **Terlambat!**\nAbsensi **{nama_karyawan}** berhasil dicatat pada pukul {waktu_sekarang.strftime('%H:%M:%S')} WIB (Melewati jam 08:00).\n\n{info_backup}"

                # Reset State & Refresh Kamera
                for key in ["user_lat", "user_lon", "gps_accuracy", "boleh_scan"]:
                    st.session_state.pop(key, None)

                st.session_state['counter_reset'] += 1
                st.rerun()
            else:
                st.warning(f"⚠️ **{nama_karyawan}** sudah melakukan absensi sebelumnya hari ini ({hari_ini}). Data duplikat ditolak.")
        else:
            st.error("❌ **QR Code Tidak Valid / Tidak Terbaca!** Pastikan posisi tegak lurus, fokus, dan pencahayaan cukup terang.")

# ====================================================
# 7. PANEL ADMIN (MONITORING, RESTORE & EXPORT)
# ====================================================
st.markdown("---")
st.markdown("### 📊 Panel Monitoring Absensi Real-time")

df_absen = muat_data_absen()

if not df_absen.empty:
    st.dataframe(df_absen, use_container_width=True)
else:
    st.info("📭 Belum ada riwayat data presensi karyawan yang tercatat untuk hari ini.")

st.write("")

col1, col2, col3 = st.columns(3)
with col1:
    waktu_unduh = datetime.now(TZ_WIB).strftime("%Y%m%d_%H%M%S")
    data_excel = to_excel(df_absen)
    st.download_button(
        label="📥 Unduh (Excel)",
        data=data_excel,
        file_name=f"log_absensi_{waktu_unduh}_WIB.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True
    )

with col2:
    if st.button("♻️ Restore Sheets", type="secondary", use_container_width=True):
        with st.spinner("Menarik data dari Google Sheets ke SQLite..."):
            ok, pesan, jml_baru, jml_lewat = restore_dari_google_sheets()
        if ok:
            st.session_state['notifikasi_sukses'] = f"♻️ {pesan}"
        else:
            st.session_state['notifikasi_peringatan'] = f"⚠️ {pesan}"
        st.rerun()

with col3:
    if st.button("🗑️ Reset Log", type="secondary", use_container_width=True):
        st.session_state['konfirmasi_reset'] = True

if st.session_state.get('konfirmasi_reset', False):
    st.write("")
    st.warning("⚠️ **PERINGATAN:** Tindakan ini bersifat destruktif dan akan menghapus seluruh data riwayat absensi secara permanen.")

    input_pass = st.text_input("Masukkan Password Keamanan Admin:", type="password", key="pass_reset_admin")

    c_sub1, c_sub2 = st.columns(2)
    with c_sub1:
        if st.button("❌ Batalkan", use_container_width=True, key="btn_batal_reset"):
            st.session_state['konfirmasi_reset'] = False
            st.rerun()

    with c_sub2:
        if st.button("🔥 Hapus Permanen Sekarang", type="primary", use_container_width=True, key="btn_eksekusi_reset"):
            if input_pass == "admin123":
                conn = sqlite3.connect(DB_NAME)
                cursor = conn.cursor()
                cursor.execute("DELETE FROM absensi")
                conn.commit()
                conn.close()

                st.session_state.pop('konfirmasi_reset', None)
                st.session_state['notifikasi_sukses'] = "🗑️ Seluruh riwayat log absensi berhasil dibersihkan secara permanen!"
                st.rerun()
            else:
                st.error("❌ Password Admin salah! Aksi dibatalkan.")
