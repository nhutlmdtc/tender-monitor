# 🎯 Tender Monitor

Tự động giám sát gói thầu từ **muasamcong.mpi.gov.vn**, lọc theo tiêu chí và đẩy lên Google Sheet.  
Chạy tự động 2 lần/ngày trên GitHub Actions - **không cần để máy bật**.

## ✨ Tính năng

- 🔍 Quét tự động gói thầu mới mỗi ngày
- 🎯 Lọc theo: tỉnh, giá, lĩnh vực, từ khóa
- 📊 Đẩy lên Google Sheet với 3 tab + format thông minh
- 🚦 Highlight gói sắp hết hạn (đỏ/cam/xám)
- 📅 Auto-tracking trạng thái HSDT
- ☁️ Chạy 24/7 trên GitHub Actions miễn phí

## 📁 Cấu trúc

```
tender-monitor/
├── tender_monitor.py        # Code chính
├── config.yaml              # ⭐ Cấu hình filter (sửa file này)
├── requirements.txt         # Thư viện
├── credentials.json         # ⚠️ KHÔNG commit - bí mật
├── tenders.db               # Database local
├── .gitignore
└── .github/
    └── workflows/
        └── schedule.yml     # GitHub Actions workflow
```

## 🚀 Cách dùng

### Chạy local (Windows)

```cmd
pip install -r requirements.txt
playwright install msedge
python tender_monitor.py
```

### Chạy trên GitHub Actions (auto)

Đã setup sẵn - chạy 8h và 16h hàng ngày (giờ VN). Xem tab **Actions** trên GitHub.

## ⚙️ Cấu hình - Chỉnh sửa `config.yaml`

```yaml
# Phạm vi quét
days_back: 1

# Tỉnh quan tâm
provinces:
  - "An Giang"
  - "Đồng Tháp"
  # ... thêm/bớt tỉnh

# Bộ lọc
filters:
  price_min: 300_000_000
  price_max: 5_000_000_000
  fields: [TV, XL]
  
  keywords_must_have:
    - "xây dựng"
    - "thi công"
    # ...
```

## 📊 Google Sheet

Có 3 tab:
1. **Gói thầu** - Tất cả gói qua filter (data chính)
2. **Đang theo dõi** - Auto-pull các gói trạng thái "Đang xem/Đang làm HSDT/Đã nộp"
3. **Lịch nộp HSDT** - Sort theo deadline gần nhất

### Cập nhật trạng thái thủ công

Trong Tab "Gói thầu", cột **K (Trạng thái)** có dropdown:
- Mới (mặc định)
- Đang xem
- Đang làm HSDT
- Đã nộp
- Bỏ qua
- Đã trúng
- Trượt

Khi đổi trạng thái, gói sẽ tự động xuất hiện ở các tab khác.

## 🔐 GitHub Secrets

Cần tạo 1 secret tên `GOOGLE_CREDENTIALS` chứa nội dung file `credentials.json`.

Hướng dẫn:
1. Repo → Settings → Secrets and variables → Actions
2. New repository secret
3. Name: `GOOGLE_CREDENTIALS`
4. Value: Paste toàn bộ nội dung file `credentials.json`

## 🆘 Troubleshooting

### "Không bắt được token"
- Trang muasamcong có thể đang bảo trì - thử lại sau 30 phút
- Trên GitHub: xem tab Actions → click run lỗi → xem logs

### "Permission denied" với Google Sheet
- Kiểm tra đã share Sheet với email Service Account chưa
- Xem trong `credentials.json`, field `client_email`

### Workflow không chạy auto
- GitHub có thể delay schedule 5-15 phút
- Repo phải có activity gần đây (commit mới) - GitHub disable schedule cho repo bỏ hoang

## 📝 License

MIT
