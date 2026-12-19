# Media Hub សម្រាប់ iPhone (ហ្វ្រី ១០០% • ផ្តាច់ពីកុំព្យូទ័រទាំងស្រុង)

អែបនេះដំណើរការជា **Web App (PWA)** លើ iPhone ជាមួយមុខងាររក្សាទុកវីដេអូ និង MP3 **ផ្ទាល់ក្នុងទូរស័ព្ទ iPhone (Offline Storage)** ហើយភ្ជាប់ទៅ Cloud Server ហ្វ្រី (Render.com សូន្យដុល្លារ មិនបាច់ប្រើកាតធនាគារ) សម្រាប់ទាញវីដេអូពី Bilibili, YouTube, TikTok និង Facebook។

## ជំហានដំឡើងហ្វ្រី (ធ្វើតែម្តង ប្រើបានរហូត មិនបាច់បើកកុំព្យូទ័រ)

1. **បង្កើត GitHub Repository ថ្មីមួយ (Free)៖**
   - ចូលទៅ `https://github.com/new` ដាក់ឈ្មោះ `media-hub-iphone` រួចចុច **Create repository**។
   - ចុច **uploading an existing file** រួចទាញហ្វាលទាំង ៣ ក្នុង Folder នេះ (`Dockerfile`, `render.yaml`, `server.py`) ដាក់ចូល ហើយចុច **Commit changes**។

2. **ដាក់លើ Render Cloud ហ្វ្រី (សូន្យដុល្លារ មិនបាច់ដាក់កាត)៖**
   - ចូលទៅ `https://render.com` បង្កើតគណនីដោយភ្ជាប់ជាមួយ **GitHub**។
   - ចុច **New +** → **Web Service** → រើស Repository `media-hub-iphone`។
   - ត្រង់ Plan រើសយក **Free ($0/month)** រួចចុច **Deploy Web Service**។
   - រង់ចាំប្រហែល ២ ទៅ ៣ នាទី នឹងទទួលបានលីង `https://media-hub-iphone-xxxx.onrender.com`។

3. **ដាក់អាយខុនជាអែបលើអេក្រង់ iPhone៖**
   - បើកលីង `https://...onrender.com` នោះក្នុង **Safari** លើ iPhone។
   - ចុចប៊ូតុង **Share** (ប្រអប់មានព្រួញឡើងលើ) → រើស **Add to Home Screen** → ចុច **Add**។

## ចំណុចពិសេសពេលប្រើលើ iPhone
- **មិនអស់សុពលភាព ៧ ថ្ងៃ** ដូចការដាក់តាម Xcode ហ្វ្រីទេ។
- **បិទ MacBook ទុកចោលបាន** យក iPhone ទៅប្រើតាម 4G/5G នៅគ្រប់ទីកន្លែង។
- **វីដេអូ និង MP3 ដែលដោនរួច ស្ថិតក្នុងអង្គចងចាំ iPhone ផ្ទាល់**៖ ទោះអត់អ៊ីនធឺណិត (Airplane Mode) ក៏បើកអែប ចាក់វីដេអូ ចាក់ MP3 សារ៉េសំឡេង (Bass/Mid/Treble/Volume/Speed) Export និងចុច **ស៊ែរ (↗) → Save Video** ចូល Photos ឬផ្ញើទៅ Telegram/CapCut បានភ្លាមៗ!
