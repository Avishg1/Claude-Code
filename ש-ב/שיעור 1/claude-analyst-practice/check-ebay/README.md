# סורק S3XY Knob ב-eBay

היישום סורק את eBay כל שעתיים ומחפש את **S3XY Knob** לטסלה. הוא שומר רק פריטים שנשלחים לישראל, בונה דוח HTML בעיצוב שמזכיר את eBay, ושולח אותו במייל וב-WhatsApp.

## מה יש בדוח
- טבלה עם תמונה, כותרת, מצב הפריט, מחיר, עלות משלוח לישראל, מחיר כולל וכפתור "צפה בפריט"
- סינון לפי מצב (חדש / משומש / מחודש / לחלקים), חיפוש בכותרת ומיון לפי מחיר
- תגית "חדש בסריקה" לפריטים שלא הופיעו בסריקה הקודמת
- הדוח האחרון נשמר בקובץ `reports/latest.html`

## הגדרה (פעם אחת)
1. **מפתחות eBay:** נרשמים בחינם ב-https://developer.ebay.com, יוצרים Application Keyset מסוג **Production**, ומעתיקים את `App ID` ואת `Cert ID` לשדות `EBAY_CLIENT_ID` ו-`EBAY_CLIENT_SECRET` בקובץ `config.env`.
2. **מייל (Gmail):** מפעילים אימות דו-שלבי, יוצרים סיסמת אפליקציה ב-https://myaccount.google.com/apppasswords ומדביקים אותה ב-`SMTP_PASSWORD`.
3. **WhatsApp (CallMeBot):** שומרים באנשי הקשר את המספר `+34 644 66 32 62` ושולחים לו בוואטסאפ את ההודעה `I allow callmebot to send me messages`. מקבלים בחזרה apikey, ומעדכנים את `CALLMEBOT_APIKEY` ואת `WHATSAPP_PHONE` (בפורמט `+9725XXXXXXXX`).
4. **בדיקה:** `python ebay_scanner.py --no-send` (סריקה ודוח בלי שליחה), ואחר כך `python ebay_scanner.py` (כולל שליחה).
5. **תזמון כל שעתיים:** `pwsh -File setup_schedule.ps1`. להסרת המשימה: `pwsh -File setup_schedule.ps1 -Remove`.

## חיפוש פריט אחר
- **מסך חיפוש:** לחיצה כפולה על `search.cmd` (או `python ebay_scanner.py --serve`) פותחת את הדפדפן. מקלידים פריט בשורת החיפוש ולוחצים "חיפוש", ו-eBay נסרק מיד. שורת חיפוש ריקה מחפשת את פריט ברירת המחדל (S3XY Knob). המסך פועל כל עוד החלון השחור פתוח.
- **שורת פקודה:** `python ebay_scanner.py --query "Tesla floor mats"` סורק את הפריט ושולח במייל וב-WhatsApp. הדוח נשמר ב-`reports/latest_<שם-הפריט>.html`.
- **תזמון לפריט אחר:** `pwsh -File setup_schedule.ps1 -Query "Tesla floor mats"` רושם משימה נפרדת כל שעתיים.
- בפריט שאינו ברירת המחדל, כל מילה שהוקלדה חייבת להופיע בכותרת המודעה.
- לשינוי פריט ברירת המחדל: `DEFAULT_ITEM` ב-`config.env` (ויחד איתו `SEARCH_QUERIES` ו-`TITLE_REGEX`).

## אתר ציבורי (Render)
כל מי שיש לו את הקישור יכול להיכנס ולחפש פריט משלו. ההגדרה נמצאת בקובץ `render.yaml` בתיקייה הראשית של המאגר.
- במצב ציבורי לא נשלחים מייל או WhatsApp, ולא נשמר מעקב "חדשים בסריקה".
- תוצאות נשמרות במטמון ל-10 דקות, וכל גולש מוגבל ל-20 חיפושים ב-10 דקות (`RATE_LIMIT_PER_10MIN`), כדי לשמור על מכסת eBay.
- המפתחות של eBay מוזנים רק באתר של Render (Environment) ולא נשמרים במאגר.
- במסלול החינמי השרת "נרדם" אחרי 15 דקות בלי גולשים, והכניסה הראשונה אחרי זה לוקחת כחצי דקה.

## פקודות
| פקודה | מה היא עושה |
|---|---|
| `python ebay_scanner.py` | סריקה אחת של פריט ברירת המחדל, דוח ושליחה |
| `python ebay_scanner.py --query "פריט"` | סריקה של פריט אחר, דוח ושליחה |
| `python ebay_scanner.py --serve` | מסך חיפוש בדפדפן |
| `python ebay_scanner.py --no-send` | סריקה ודוח בלי שליחה |
| `python ebay_scanner.py --demo --no-send` | דוח עם נתוני הדגמה, בלי מפתחות |
| `python ebay_scanner.py --loop` | ריצה רציפה, במקום משימה מתוזמנת |

אם `SEND_ONLY_WHEN_NEW=true`, ההודעות נשלחות רק כשמופיע פריט חדש. היומן נשמר ב-`logs/scanner.log`.

---
© כל הזכויות שמורות לאבישי גרינברג
