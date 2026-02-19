import logging
import requests
import pandas as pd
import numpy as np
import ta
from datetime import datetime, timedelta
import pytz
import json
import os
from flask import Flask, request
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

# ========== BOT AYARLARI ==========
TOKEN = "8389641381:AAFASbAUCrIA-HYCaTlSAvfOFPRNtKWbaPs"
BOT_VERSION = "5.0 - ICT PRO FULL"

# ========== iTICK API ==========
ITICK_TOKEN = "ad90fa8a36334465a5241b9696dd74d92e4919782a9745059fae7c90fd3196e9"

# ========== HABER API ==========
HABER_API = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)

# Flask uygulaması (Render için)
app_flask = Flask(__name__)
telegram_app = Application.builder().token(TOKEN).build()

# ========== DESTEKLENEN PARİTELER ==========
PARITELER = {
    "EURUSD": "Euro / Dolar",
    "GBPUSD": "Sterlin / Dolar", 
    "USDJPY": "Dolar / Yen",
    "AUDUSD": "Avustralya Doları / Dolar",
    "USDCAD": "Dolar / Kanada Doları",
    "USDCHF": "Dolar / İsviçre Frangı",
    "NZDUSD": "Yeni Zelanda Doları / Dolar",
    "XAUUSD": "Altın / Dolar",
    "BTCUSD": "Bitcoin / Dolar"
}

# ========== iTICK API'DEN VERİ ÇEKME ==========
def forex_verisi_cek(parite, periyot="1h", bard_sayisi=200):
    try:
        periyot_kodu = {
            "5min": 2, "15min": 3, "30min": 4, "1h": 5, "4h": 6, "1d": 7
        }.get(periyot, 5)
        
        url = f"https://api.itick.org/forex/kline?region=GB&code={parite}&kType={periyot_kodu}&limit={bard_sayisi}"
        headers = {"accept": "application/json", "token": ITICK_TOKEN}
        
        response = requests.get(url, headers=headers, timeout=10)
        veri = response.json()
        
        if "data" not in veri or len(veri["data"]) == 0:
            return None
        
        mumlar = veri["data"]
        df = pd.DataFrame(mumlar)
        df = df.rename(columns={"t": "tarih", "o": "acilis", "h": "yuksek", "l": "dusuk", "c": "kapanis", "v": "hacim"})
        df["tarih"] = pd.to_datetime(df["tarih"], unit='s')
        df = df.sort_values("tarih")
        return df
        
    except Exception as hata:
        print(f"❌ Veri çekme hatası: {hata}")
        return None

# ========== HABER TAKVİMİ ==========
def haberleri_cek():
    try:
        response = requests.get(HABER_API, timeout=10)
        haberler = response.json()
        
        yuksek_etkili = []
        simdi = datetime.now(pytz.UTC)
        
        for haber in haberler:
            if haber.get('impact') == 'High':
                haber_tarihi = datetime.strptime(haber['date'], '%Y-%m-%dT%H:%M:%S%z')
                if haber_tarihi > simdi and haber_tarihi < simdi + timedelta(hours=24):
                    yuksek_etkili.append({
                        'baslik': haber['title'],
                        'tarih': haber_tarihi,
                        'para_birimi': haber['country'],
                        'onceki': haber.get('previous', 'N/A'),
                        'beklenti': haber.get('forecast', 'N/A')
                    })
        return yuksek_etkili[:5]
    except:
        return []

# ========== LİKİDİTE BÖLGELERİ ==========
def likidite_bölgeleri_bul(df):
    son_50 = df.tail(50)
    bsl = son_50["yuksek"].max()
    ssl = son_50["dusuk"].min()
    son_fiyat = df["kapanis"].iloc[-1]
    
    return {
        "bsl": bsl, "ssl": ssl, "son_fiyat": son_fiyat,
        "bsl_mesafe": ((bsl - son_fiyat) / son_fiyat) * 100,
        "ssl_mesafe": ((son_fiyat - ssl) / son_fiyat) * 100
    }

# ========== FVG TESPİTİ ==========
def fvg_tespit(df):
    fvg_bolgeleri = []
    for i in range(2, len(df)-1):
        onceki = df.iloc[i-2]
        simdiki = df.iloc[i]
        
        if onceki["yuksek"] < simdiki["dusuk"]:
            fvg_bolgeleri.append({"tip": "Bullish FVG", "ust": simdiki["dusuk"], "alt": onceki["yuksek"]})
        if onceki["dusuk"] > simdiki["yuksek"]:
            fvg_bolgeleri.append({"tip": "Bearish FVG", "ust": onceki["dusuk"], "alt": simdiki["yuksek"]})
    return fvg_bolgeleri[-3:]

# ========== ORDER BLOCK ==========
def order_block_tespit(df):
    ob_bolgeleri = []
    for i in range(1, len(df)-5):
        simdiki = df.iloc[i]
        mum_boyutu = abs(simdiki["yuksek"] - simdiki["dusuk"])
        ortalama_boyut = df["yuksek"].rolling(20).mean().iloc[i] - df["dusuk"].rolling(20).mean().iloc[i]
        
        if mum_boyutu > ortalama_boyut * 1.5:
            if simdiki["kapanis"] > simdiki["acilis"]:
                ob_bolgeleri.append({"tip": "Bullish OB", "ust": simdiki["yuksek"], "alt": simdiki["dusuk"]})
            else:
                ob_bolgeleri.append({"tip": "Bearish OB", "ust": simdiki["yuksek"], "alt": simdiki["dusuk"]})
    return ob_bolgeleri[-3:]

# ========== PİYASA YAPISI ==========
def piyasa_yapisi_analiz(df):
    son_20 = df.tail(20)
    yuksekler, dusukler = [], []
    
    for i in range(2, len(son_20)-2):
        if son_20["yuksek"].iloc[i] > son_20["yuksek"].iloc[i-1] and son_20["yuksek"].iloc[i] > son_20["yuksek"].iloc[i+1]:
            yuksekler.append(son_20["yuksek"].iloc[i])
        if son_20["dusuk"].iloc[i] < son_20["dusuk"].iloc[i-1] and son_20["dusuk"].iloc[i] < son_20["dusuk"].iloc[i+1]:
            dusukler.append(son_20["dusuk"].iloc[i])
    
    trend = "YATAY"
    if len(yuksekler) > 1 and len(dusukler) > 1:
        if yuksekler[-1] > yuksekler[-2] and dusukler[-1] > dusukler[-2]:
            trend = "YÜKSELEN (HH/HL)"
        elif yuksekler[-1] < yuksekler[-2] and dusukler[-1] < dusukler[-2]:
            trend = "DÜŞEN (LH/LL)"
    
    return {"trend": trend}

# ========== ICT SEANS ==========
def seans_analizi():
    turkey_tz = pytz.timezone('Europe/Istanbul')
    now = datetime.now(turkey_tz)
    saat = now.hour
    
    if 10 <= saat < 13:
        return "Londra Seansı", "Londra Killzone", now.strftime("%H:%M")
    elif 15 <= saat < 18:
        return "New York Seansı", "NY Killzone", now.strftime("%H:%M")
    elif 3 <= saat < 5:
        return "Asya Seansı", "Tokyo Killzone", now.strftime("%H:%M")
    else:
        return "Diğer Seans", "Bekleme", now.strftime("%H:%M")

# ========== ANA KARAR ==========
def ana_karar_ver(parite, df, haberler):
    likidite = likidite_bölgeleri_bul(df)
    fvg_bolgeleri = fvg_tespit(df)
    ob_bolgeleri = order_block_tespit(df)
    piyasa = piyasa_yapisi_analiz(df)
    seans, killzone, saat = seans_analizi()
    
    son_fiyat = df["kapanis"].iloc[-1]
    long_puan, short_puan = 0, 0
    nedenler = []
    
    if "YÜKSELEN" in piyasa["trend"]:
        long_puan += 2
        nedenler.append(f"📈 Trend yükselen")
    
    if likidite["bsl_mesafe"] < 1:
        short_puan += 1
        nedenler.append(f"🎯 BSL'ye yakın")
    if likidite["ssl_mesafe"] < 1:
        long_puan += 1
        nedenler.append(f"🎯 SSL'ye yakın")
    
    for fvg in fvg_bolgeleri:
        if fvg["tip"] == "Bullish FVG" and fvg["alt"] <= son_fiyat <= fvg["ust"]:
            long_puan += 2
            nedenler.append("🕳️ Bullish FVG'de")
    
    for ob in ob_bolgeleri:
        if ob["tip"] == "Bullish OB" and ob["alt"] <= son_fiyat <= ob["ust"]:
            long_puan += 2
            nedenler.append("🔲 Bullish OB'de")
    
    if long_puan > short_puan + 1:
        karar = "🟢🟢 GÜÇLÜ AL"
        tp = son_fiyat * 1.005
        sl = son_fiyat * 0.998
    elif long_puan > short_puan:
        karar = "🟢 AL"
        tp = son_fiyat * 1.003
        sl = son_fiyat * 0.9985
    elif short_puan > long_puan + 1:
        karar = "🔴🔴 GÜÇLÜ SAT"
        tp = son_fiyat * 0.995
        sl = son_fiyat * 1.002
    elif short_puan > long_puan:
        karar = "🔴 SAT"
        tp = son_fiyat * 0.997
        sl = son_fiyat * 1.0015
    else:
        karar = "⚪ BEKLE"
        tp = son_fiyat
        sl = son_fiyat
    
    return {
        "karar": karar, "fiyat": son_fiyat, "tp": tp, "sl": sl,
        "nedenler": nedenler[:5], "long_puan": long_puan, "short_puan": short_puan,
        "seans": seans, "killzone": killzone, "saat": saat
    }

# ========== TELEGRAM KOMUTLARI ==========
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"🤖 *ICT PRO BOT V{BOT_VERSION}*\n\n"
        "📊 **ÖZELLİKLER:**\n"
        "• iTick API (10ms)\n• Haber takvimi\n• Likidite bölgeleri\n"
        "• FVG tespiti\n• Order Block\n• Piyasa yapısı\n• Killzone\n\n"
        "**Kullanım:** `EURUSD` yazın",
        parse_mode="Markdown"
    )

async def yardim(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("📋 /start - Başlat\n/pariteler - Listele\n/haberler - Haberler")

async def pariteler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mesaj = "🌍 *PARİTELER*\n"
    for p, a in PARITELER.items():
        mesaj += f"• `{p}` - {a}\n"
    await update.message.reply_text(mesaj, parse_mode="Markdown")

async def haberler_komut(update: Update, context: ContextTypes.DEFAULT_TYPE):
    haberler = haberleri_cek()
    if haberler:
        mesaj = "📰 *YÜKSEK ETKİLİ HABERLER*\n\n"
        for h in haberler:
            mesaj += f"• {h['baslik']}\n  ⏰ {h['tarih'].strftime('%H:%M')}\n"
        await update.message.reply_text(mesaj, parse_mode="Markdown")
    else:
        await update.message.reply_text("📰 Haber yok")

async def mesaj_al(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parite = update.message.text.upper().strip()
    if parite not in PARITELER:
        await update.message.reply_text("❌ Geçersiz parite")
        return
    
    await update.message.reply_text(f"🔍 {parite} analiz ediliyor...")
    df = forex_verisi_cek(parite)
    if df is None:
        await update.message.reply_text("❌ Veri alınamadı")
        return
    
    haberler = haberleri_cek()
    sonuc = ana_karar_ver(parite, df, haberler)
    seans, killzone, saat = seans_analizi()
    
    mesaj = (
        f"{sonuc['karar'].split()[0]} *{parite} ANALİZ*\n"
        f"⏰ {saat} | {seans}\n🎯 {killzone}\n\n"
        f"**💰 FİYAT:** {sonuc['fiyat']:.5f}\n"
        f"**🔄 KARAR:** {sonuc['karar']}\n"
        f"**🎯 TP:** {sonuc['tp']:.5f}\n"
        f"**🛑 SL:** {sonuc['sl']:.5f}\n\n"
        f"**📊 PUAN:** LONG:{sonuc['long_puan']} SHORT:{sonuc['short_puan']}\n\n"
        f"**💡 NEDENLER:**\n"
    )
    for i, n in enumerate(sonuc["nedenler"], 1):
        mesaj += f"{i}. {n}\n"
    
    await update.message.reply_text(mesaj, parse_mode="Markdown")

# ========== WEBHOOK ==========
@app_flask.route(f"/{TOKEN}", methods=["POST"])
def webhook():
    update = Update.de_json(request.get_json(force=True), telegram_app.bot)
    telegram_app.update_queue.put(update)
    return "OK", 200

@app_flask.route("/")
def index():
    return "🤖 ICT PRO BOT Çalışıyor!", 200

# ========== ANA ==========
def main():
    print("="*60)
    print(f"🤖 ICT PRO BOT V{BOT_VERSION}")
    print("="*60)
    print("✅ iTick API Aktif")
    print("✅ Haber Takvimi Aktif")
    print("✅ ICT Analiz Aktif")
    print("="*60)
    print("🚀 Render'da çalışıyor...")
    print("="*60)
    
    telegram_app.add_handler(CommandHandler("start", start))
    telegram_app.add_handler(CommandHandler("yardim", yardim))
    telegram_app.add_handler(CommandHandler("pariteler", pariteler))
    telegram_app.add_handler(CommandHandler("haberler", haberler_komut))
    telegram_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, mesaj_al))
    
    port = int(os.environ.get("PORT", 5000))
    app_flask.run(host="0.0.0.0", port=port)

if __name__ == "__main__":
    main()