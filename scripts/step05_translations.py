"""PFMS Step 5: Telugu and Hindi catalogs (.po + compiled .mo) and final test run."""
import array, re, struct, subprocess, sys
from pathlib import Path

ROOT = Path.cwd()
if not (ROOT / "reminders/services.py").exists():
    sys.exit("Run Step 4 first.")

# English message -> (Telugu, Hindi). Anything missing falls back to English.
TR = {
"Home": ("హోమ్", "होम"),
"Payments": ("చెల్లింపులు", "भुगतान"),
"Loans": ("రుణాలు", "ऋण"),
"Reports": ("నివేదికలు", "रिपोर्ट"),
"Settings": ("సెట్టింగ్‌లు", "सेटिंग्स"),
"Main navigation": ("ప్రధాన నావిగేషన్", "मुख्य नेविगेशन"),
"Account menu": ("ఖాతా మెనూ", "खाता मेनू"),
"Sign out": ("సైన్ అవుట్", "साइन आउट"),
"Notifications": ("నోటిఫికేషన్లు", "सूचनाएँ"),
"No notifications yet.": ("ఇంకా నోటిఫికేషన్లు లేవు.", "अभी कोई सूचना नहीं।"),
"See all": ("అన్నీ చూడండి", "सभी देखें"),
"Mark all as read": ("అన్నీ చదివినట్లు గుర్తించండి", "सभी को पढ़ा हुआ चिह्नित करें"),
"Plan. Remind. Confirm.": ("ప్లాన్ చేయండి. గుర్తు చేయండి. నిర్ధారించండి.", "योजना बनाएँ। याद दिलाएँ। पुष्टि करें।"),
"Language": ("భాష", "भाषा"),
"Save": ("సేవ్ చేయండి", "सहेजें"),
"Save changes": ("మార్పులను సేవ్ చేయండి", "बदलाव सहेजें"),
"Cancel": ("రద్దు చేయండి", "रद्द करें"),
"Edit": ("సవరించండి", "संपादित करें"),
"Deactivate": ("నిలిపివేయండి", "निष्क्रिय करें"),
"Reactivate": ("మళ్లీ ప్రారంభించండి", "फिर से सक्रिय करें"),
"Add payment": ("చెల్లింపు జోడించండి", "भुगतान जोड़ें"),
"All": ("అన్నీ", "सभी"),
"Close": ("మూసివేయండి", "बंद करें"),
"Undo": ("వెనక్కి తీసుకోండి", "पूर्ववत करें"),
"Undone": ("వెనక్కి తీసుకున్నారు", "पूर्ववत किया गया"),
"Paid": ("చెల్లించారు", "भुगतान किया"),
"Upcoming": ("రాబోయేవి", "आगामी"),
"Due today": ("ఈరోజు చెల్లించాలి", "आज देय"),
"Awaiting confirmation": ("నిర్ధారణ కోసం వేచి ఉంది", "पुष्टि की प्रतीक्षा में"),
"Partially paid": ("పాక్షికంగా చెల్లించారు", "आंशिक भुगतान"),
"No payment due": ("చెల్లింపు అవసరం లేదు", "कोई भुगतान देय नहीं"),
"Cancelled": ("రద్దు చేయబడింది", "रद्द"),
"Needs confirmation": ("నిర్ధారణ అవసరం", "पुष्टि आवश्यक"),
"Needs your confirmation": ("మీ నిర్ధారణ అవసరం", "आपकी पुष्टि आवश्यक है"),
"Amount to be confirmed": ("మొత్తం నిర్ధారించాలి", "राशि की पुष्टि बाकी"),
"To be confirmed": ("నిర్ధారించాలి", "पुष्टि बाकी"),
"Estimated": ("అంచనా", "अनुमानित"),
"Monthly schedule": ("నెలవారీ షెడ్యూల్", "मासिक अनुसूची"),
"Previous month": ("గత నెల", "पिछला महीना"),
"Next month": ("తదుపరి నెల", "अगला महीना"),
"This month": ("ఈ నెల", "इस महीने"),
"Scheduled this month": ("ఈ నెల షెడ్యూల్ చేసినవి", "इस महीने निर्धारित"),
"Confirmed paid": ("నిర్ధారించిన చెల్లింపులు", "पुष्टि किया गया भुगतान"),
"Remaining to confirm": ("నిర్ధారించాల్సినవి", "पुष्टि के लिए शेष"),
"Amount due": ("చెల్లించాల్సిన మొత్తం", "देय राशि"),
"Remaining": ("మిగిలినది", "शेष"),
"Confirm a payment": ("చెల్లింపును నిర్ధారించండి", "भुगतान की पुष्टि करें"),
"Confirm payment": ("చెల్లింపును నిర్ధారించండి", "भुगतान की पुष्टि करें"),
"Only confirm money you have actually paid. PFMS never moves money for you.": ("మీరు నిజంగా చెల్లించిన డబ్బును మాత్రమే నిర్ధారించండి. PFMS మీ తరఫున డబ్బు పంపదు.", "केवल वही राशि सत्यापित करें जो आपने वास्तव में चुकाई है। PFMS आपके लिए पैसे नहीं भेजता।"),
"Confirmation history": ("నిర్ధారణ చరిత్ర", "पुष्टि इतिहास"),
"No payments confirmed yet.": ("ఇంకా ఏ చెల్లింపూ నిర్ధారించలేదు.", "अभी तक किसी भुगतान की पुष्टि नहीं हुई।"),
"Remind me later": ("తర్వాత గుర్తు చేయండి", "बाद में याद दिलाएँ"),
"Pause reminders": ("రిమైండర్లను ఆపండి", "रिमाइंडर रोकें"),
"Update bill amount": ("బిల్లు మొత్తాన్ని నవీకరించండి", "बिल राशि अपडेट करें"),
"Save bill amount": ("బిల్లు మొత్తాన్ని సేవ్ చేయండి", "बिल राशि सहेजें"),
"No payments yet": ("ఇంకా చెల్లింపులు లేవు", "अभी कोई भुगतान नहीं"),
"Add your first payment": ("మీ మొదటి చెల్లింపును జోడించండి", "अपना पहला भुगतान जोड़ें"),
"Deactivated payments": ("నిలిపివేసిన చెల్లింపులు", "निष्क्रिय भुगतान"),
"Deactivated": ("నిలిపివేయబడింది", "निष्क्रिय"),
"Next:": ("తదుపరి:", "अगला:"),
"Paid history": ("చెల్లింపుల చరిత్ర", "भुगतान इतिहास"),
"Add loan": ("రుణం జోడించండి", "ऋण जोड़ें"),
"Add a loan": ("రుణం జోడించండి", "ऋण जोड़ें"),
"No loans yet": ("ఇంకా రుణాలు లేవు", "अभी कोई ऋण नहीं"),
"Installments": ("వాయిదాలు", "किस्तें"),
"Installment amount": ("వాయిదా మొత్తం", "किस्त राशि"),
"Installments remaining": ("మిగిలిన వాయిదాలు", "शेष किस्तें"),
"Remaining scheduled installments": ("మిగిలిన షెడ్యూల్ వాయిదాలు", "शेष निर्धारित किस्तें"),
"Confirmed paid so far": ("ఇప్పటివరకు నిర్ధారించిన చెల్లింపులు", "अब तक पुष्टि किया गया भुगतान"),
"All installments paid": ("అన్ని వాయిదాలు చెల్లించారు", "सभी किस्तें चुकाई गईं"),
"per month": ("నెలకు", "प्रति माह"),
"These figures count scheduled installments only. They are not your outstanding loan balance.": ("ఈ గణాంకాలు షెడ్యూల్ చేసిన వాయిదాలను మాత్రమే లెక్కిస్తాయి. ఇవి మీ మిగిలిన రుణ బకాయి కాదు.", "ये आंकड़े केवल निर्धारित किस्तों को गिनते हैं। ये आपकी बकाया ऋण राशि नहीं हैं।"),
"Figures count scheduled installments only. They are not your outstanding loan balance.": ("గణాంకాలు షెడ్యూల్ చేసిన వాయిదాలను మాత్రమే లెక్కిస్తాయి. ఇవి మీ మిగిలిన రుణ బకాయి కాదు.", "आंकड़े केवल निर्धारित किस्तों को गिनते हैं। ये आपकी बकाया ऋण राशि नहीं हैं।"),
"%(a)s of %(b)s installments paid": ("%(b)s లో %(a)s వాయిదాలు చెల్లించారు", "%(b)s में से %(a)s किस्तें चुकाई गईं"),
"Loan / EMI": ("రుణం / EMI", "ऋण / EMI"),
"Credit card bill": ("క్రెడిట్ కార్డ్ బిల్లు", "क्रेडिट कार्ड बिल"),
"Rent": ("అద్దె", "किराया"),
"Utility bill": ("యుటిలిటీ బిల్లు", "उपयोगिता बिल"),
"Other commitment": ("ఇతర బాధ్యత", "अन्य प्रतिबद्धता"),
"One-time": ("ఒక్కసారి", "एक बार"),
"Every month": ("ప్రతి నెల", "हर महीने"),
"Every 3 months": ("ప్రతి 3 నెలలకు", "हर 3 महीने"),
"Every year": ("ప్రతి సంవత్సరం", "हर साल"),
"Fixed amount": ("స్థిర మొత్తం", "निश्चित राशि"),
"Estimated amount": ("అంచనా మొత్తం", "अनुमानित राशि"),
"Amount not known yet": ("మొత్తం ఇంకా తెలియదు", "राशि अभी ज्ञात नहीं"),
"Actual bill amount": ("అసలు బిల్లు మొత్తం", "वास्तविक बिल राशि"),
"Name": ("పేరు", "नाम"),
"Type": ("రకం", "प्रकार"),
"How often": ("ఎంత తరచుగా", "कितनी बार"),
"Amount type": ("మొత్తం రకం", "राशि का प्रकार"),
"Amount (₹)": ("మొత్తం (₹)", "राशि (₹)"),
"Amount": ("మొత్తం", "राशि"),
"First payment date": ("మొదటి చెల్లింపు తేదీ", "पहले भुगतान की तारीख"),
"Due day of the month": ("నెలలో చెల్లింపు రోజు", "महीने का देय दिन"),
"Number of payments": ("చెల్లింపుల సంఖ్య", "भुगतानों की संख्या"),
"Last payment date": ("చివరి చెల్లింపు తేదీ", "अंतिम भुगतान की तारीख"),
"Payment method nickname": ("చెల్లింపు విధానం మారుపేరు", "भुगतान माध्यम का उपनाम"),
"Debit time": ("డెబిట్ సమయం", "डेबिट का समय"),
"Notes": ("గమనికలు", "टिप्पणियाँ"),
"Date paid": ("చెల్లించిన తేదీ", "भुगतान की तारीख"),
"Amount you paid (₹)": ("మీరు చెల్లించిన మొత్తం (₹)", "आपने चुकाई राशि (₹)"),
"Good morning": ("శుభోదయం", "सुप्रभात"),
"Good afternoon": ("శుభ మధ్యాహ్నం", "शुभ दोपहर"),
"Good evening": ("శుభ సాయంత్రం", "शुभ संध्या"),
"Here is your payment plan for the month.": ("ఈ నెల మీ చెల్లింపుల ప్రణాళిక ఇక్కడ ఉంది.", "यह इस महीने की आपकी भुगतान योजना है।"),
"Total scheduled": ("మొత్తం షెడ్యూల్ చేసినవి", "कुल निर्धारित"),
"Next payment": ("తదుపరి చెల్లింపు", "अगला भुगतान"),
"Payments needing attention": ("శ్రద్ధ అవసరమైన చెల్లింపులు", "ध्यान देने योग्य भुगतान"),
"Nothing needs your attention right now.": ("ప్రస్తుతం మీ శ్రద్ధ అవసరమైనవి ఏమీ లేవు.", "अभी किसी चीज़ पर ध्यान देने की आवश्यकता नहीं है।"),
"Payment timeline": ("చెల్లింపుల టైమ్‌లైన్", "भुगतान समयरेखा"),
"Payment breakdown": ("చెల్లింపుల విభజన", "भुगतान का विवरण"),
"Show": ("చూపించు", "दिखाएँ"),
"Choose a date": ("తేదీని ఎంచుకోండి", "तारीख चुनें"),
"All dates": ("అన్ని తేదీలు", "सभी तारीखें"),
"Monthly total": ("నెల మొత్తం", "मासिक कुल"),
"Total payments": ("మొత్తం చెల్లింపులు", "कुल भुगतान"),
"Exact amounts and details": ("ఖచ్చితమైన మొత్తాలు మరియు వివరాలు", "सटीक राशि और विवरण"),
"Did you make these payments?": ("మీరు ఈ చెల్లింపులు చేశారా?", "क्या आपने ये भुगतान किए?"),
"Confirm now": ("ఇప్పుడే నిర్ధారించండి", "अभी पुष्टि करें"),
"Remind me in 1 hour": ("1 గంటలో గుర్తు చేయండి", "1 घंटे में याद दिलाएँ"),
"Remind me tomorrow": ("రేపు గుర్తు చేయండి", "कल याद दिलाएँ"),
"No payments are scheduled for this month.": ("ఈ నెల ఏ చెల్లింపులూ షెడ్యూల్ చేయలేదు.", "इस महीने कोई भुगतान निर्धारित नहीं है।"),
"Chart could not be loaded. The details below show the same information.": ("చార్ట్ లోడ్ కాలేదు. కింది వివరాలు అదే సమాచారాన్ని చూపుతాయి.", "चार्ट लोड नहीं हो सका। नीचे दिया विवरण वही जानकारी दिखाता है।"),
"Earlier payments not yet confirmed": ("ఇంకా నిర్ధారించని పాత చెల్లింపులు", "अभी तक पुष्टि न किए गए पुराने भुगतान"),
"Summary": ("సారాంశం", "सारांश"),
"Confirmed payments": ("నిర్ధారించిన చెల్లింపులు", "पुष्टि किए गए भुगतान"),
"Forecast": ("అంచనా", "पूर्वानुमान"),
"Loan progress": ("రుణ పురోగతి", "ऋण की प्रगति"),
"Date-wise payments": ("తేదీ వారీ చెల్లింపులు", "तारीख के अनुसार भुगतान"),
"Category breakdown": ("వర్గాల వారీ విభజన", "श्रेणी के अनुसार विवरण"),
"Date": ("తేదీ", "तारीख"),
"Scheduled": ("షెడ్యూల్ చేసినవి", "निर्धारित"),
"Needed by date": ("ఈ తేదీ నాటికి అవసరం", "इस तारीख तक आवश्यक"),
"Payment": ("చెల్లింపు", "भुगतान"),
"Note": ("గమనిక", "टिप्पणी"),
"Month": ("నెల", "महीना"),
"Fixed or actual amount": ("స్థిర లేదా అసలు మొత్తం", "निश्चित या वास्तविक राशि"),
"Total expected": ("మొత్తం అంచనా", "कुल अपेक्षित"),
"Bills with amount to be confirmed": ("మొత్తం నిర్ధారించాల్సిన బిల్లులు", "राशि की पुष्टि बाकी बिल"),
"Next 3 months": ("తదుపరి 3 నెలలు", "अगले 3 महीने"),
"Next 6 months": ("తదుపరి 6 నెలలు", "अगले 6 महीने"),
"Next 12 months": ("తదుపరి 12 నెలలు", "अगले 12 महीने"),
"Forecasts include only amounts you have entered. Bills with unknown amounts are counted but never added to totals.": ("అంచనాలలో మీరు నమోదు చేసిన మొత్తాలు మాత్రమే ఉంటాయి. మొత్తం తెలియని బిల్లులను లెక్కిస్తాం కానీ మొత్తాలలో కలపం.", "पूर्वानुमान में केवल आपके दर्ज किए गए आंकड़े शामिल हैं। अज्ञात राशि वाले बिल गिने जाते हैं, लेकिन कुल में नहीं जोड़े जाते।"),
"No confirmed payments in this month.": ("ఈ నెలలో నిర్ధారించిన చెల్లింపులు లేవు.", "इस महीने कोई पुष्टि किया गया भुगतान नहीं है।"),
"Total confirmed this month": ("ఈ నెల మొత్తం నిర్ధారించినవి", "इस महीने कुल पुष्टि किया गया"),
"Your profile": ("మీ ప్రొఫైల్", "आपकी प्रोफ़ाइल"),
"Full name": ("పూర్తి పేరు", "पूरा नाम"),
"Reminder rules": ("రిమైండర్ నియమాలు", "रिमाइंडर नियम"),
"Remind me this many days before": ("ఇన్ని రోజుల ముందు గుర్తు చేయండి", "इतने दिन पहले याद दिलाएँ"),
"Numbers separated by commas, for example 7, 3, 1. Leave blank for none.": ("కామాలతో వేరు చేసిన సంఖ్యలు, ఉదా. 7, 3, 1. ఏమీ వద్దనుకుంటే ఖాళీగా ఉంచండి.", "अल्पविराम से अलग संख्याएँ, जैसे 7, 3, 1। कुछ नहीं चाहिए तो खाली छोड़ें।"),
"Remind me on the due date": ("చెల్లింపు తేదీన గుర్తు చేయండి", "देय तिथि पर याद दिलाएँ"),
"First reminder after the due date (days)": ("చెల్లింపు తేదీ తర్వాత మొదటి రిమైండర్ (రోజులు)", "देय तिथि के बाद पहला रिमाइंडर (दिन)"),
"Then repeat every (days)": ("తర్వాత ప్రతి (రోజులకు) పునరావృతం", "फिर हर (दिन) दोहराएँ"),
"Where to send reminders": ("రిమైండర్లు ఎక్కడ పంపాలి", "रिमाइंडर कहाँ भेजें"),
"In the app": ("యాప్‌లో", "ऐप में"),
"Email (saved as a file in demo mode)": ("ఇమెయిల్ (డెమో మోడ్‌లో ఫైల్‌గా సేవ్ అవుతుంది)", "ईमेल (डेमो मोड में फ़ाइल के रूप में सहेजा जाता है)"),
"SMS (simulated in demo mode)": ("SMS (డెమో మోడ్‌లో అనుకరణ)", "SMS (डेमो मोड में नकली)"),
"Add an email address to your account first.": ("ముందుగా మీ ఖాతాకు ఇమెయిల్ చిరునామా జోడించండి.", "पहले अपने खाते में ईमेल पता जोड़ें।"),
"Add a mobile number to your account first.": ("ముందుగా మీ ఖాతాకు మొబైల్ నంబర్ జోడించండి.", "पहले अपने खाते में मोबाइल नंबर जोड़ें।"),
"Enter whole numbers separated by commas.": ("కామాలతో వేరు చేసిన పూర్ణ సంఖ్యలను నమోదు చేయండి.", "अल्पविराम से अलग पूर्ण संख्याएँ दर्ज करें।"),
"Each number must be between 1 and 30.": ("ప్రతి సంఖ్య 1 నుండి 30 మధ్య ఉండాలి.", "हर संख्या 1 से 30 के बीच होनी चाहिए।"),
"Use at most 6 reminder days.": ("గరిష్టంగా 6 రిమైండర్ రోజులు మాత్రమే ఉపయోగించండి.", "अधिकतम 6 रिमाइंडर दिन ही उपयोग करें।"),
"Run reminders now": ("ఇప్పుడే రిమైండర్లను నడపండి", "अभी रिमाइंडर चलाएँ"),
"No reminder run recorded yet.": ("ఇంకా రిమైండర్ రన్ నమోదు కాలేదు.", "अभी तक कोई रिमाइंडर रन दर्ज नहीं हुआ।"),
"Last reminder run: %(t)s": ("చివరి రిమైండర్ రన్: %(t)s", "अंतिम रिमाइंडर रन: %(t)s"),
"Reminders for each payment": ("ప్రతి చెల్లింపుకు రిమైండర్లు", "हर भुगतान के लिए रिमाइंडर"),
"Custom rules": ("ప్రత్యేక నియమాలు", "कस्टम नियम"),
"Using default rules": ("డిఫాల్ట్ నియమాలు వాడుతున్నారు", "डिफ़ॉल्ट नियम उपयोग में हैं"),
"Customize": ("అనుకూలీకరించండి", "अनुकूलित करें"),
"Use default rules": ("డిఫాల్ట్ నియమాలు వాడండి", "डिफ़ॉल्ट नियम उपयोग करें"),
"Settings saved.": ("సెట్టింగ్‌లు సేవ్ చేయబడ్డాయి.", "सेटिंग्स सहेजी गईं।"),
"Reminder rules saved.": ("రిమైండర్ నియమాలు సేవ్ చేయబడ్డాయి.", "रिमाइंडर नियम सहेजे गए।"),
"Created %(n)s new reminders.": ("%(n)s కొత్త రిమైండర్లు సృష్టించబడ్డాయి.", "%(n)s नए रिमाइंडर बनाए गए।"),
"Reminders paused. The due date has not changed.": ("రిమైండర్లు నిలిపివేయబడ్డాయి. చెల్లింపు తేదీ మారలేదు.", "रिमाइंडर रोके गए। देय तिथि नहीं बदली है।"),
"This payment now uses your default reminder rules.": ("ఈ చెల్లింపు ఇప్పుడు మీ డిఫాల్ట్ రిమైండర్ నియమాలను వాడుతుంది.", "यह भुगतान अब आपके डिफ़ॉल्ट रिमाइंडर नियम उपयोग करता है।"),
"%(title)s is due in %(days)s days": ("%(title)s %(days)s రోజుల్లో చెల్లించాలి", "%(title)s %(days)s दिनों में देय है"),
"%(title)s is due tomorrow": ("%(title)s రేపు చెల్లించాలి", "%(title)s कल देय है"),
"%(title)s is due today": ("%(title)s ఈరోజు చెల్లించాలి", "%(title)s आज देय है"),
"%(title)s was due yesterday": ("%(title)s నిన్న చెల్లించాల్సి ఉంది", "%(title)s कल देय था"),
"%(title)s was due %(days)s days ago": ("%(title)s %(days)s రోజుల క్రితం చెల్లించాల్సి ఉంది", "%(title)s %(days)s दिन पहले देय था"),
"Due on %(date)s. Amount: %(amount)s. Please confirm in PFMS after you pay.": ("చెల్లింపు తేదీ %(date)s. మొత్తం: %(amount)s. చెల్లించిన తర్వాత PFMS లో నిర్ధారించండి.", "देय तिथि %(date)s। राशि: %(amount)s। भुगतान के बाद PFMS में पुष्टि करें।"),
"to be confirmed": ("నిర్ధారించాలి", "पुष्टि बाकी"),
"Due %(d)s": ("చెల్లింపు తేదీ %(d)s", "देय तिथि %(d)s"),
"Paid on %(d)s": ("%(d)s న చెల్లించారు", "%(d)s को भुगतान किया"),
"%(p)s paid": ("%(p)s చెల్లించారు", "%(p)s चुकाए गए"),
"includes %(e)s estimated": ("%(e)s అంచనా కలిపి", "%(e)s अनुमानित सहित"),
"+ %(n)s bill(s) with amount to be confirmed": ("+ మొత్తం నిర్ధారించాల్సిన %(n)s బిల్లు(లు)", "+ राशि की पुष्टि बाकी %(n)s बिल"),
"Needed by this date: %(c)s": ("ఈ తేదీ నాటికి అవసరం: %(c)s", "इस तारीख तक आवश्यक: %(c)s"),
"Welcome back": ("తిరిగి స్వాగతం", "वापसी पर स्वागत है"),
"Sign in to see your payment plan.": ("మీ చెల్లింపుల ప్రణాళిక చూడటానికి సైన్ ఇన్ చేయండి.", "अपनी भुगतान योजना देखने के लिए साइन इन करें।"),
"Email or mobile number": ("ఇమెయిల్ లేదా మొబైల్ నంబర్", "ईमेल या मोबाइल नंबर"),
"Password": ("పాస్‌వర్డ్", "पासवर्ड"),
"Forgot password?": ("పాస్‌వర్డ్ మర్చిపోయారా?", "पासवर्ड भूल गए?"),
"Sign in": ("సైన్ ఇన్", "साइन इन"),
"New to PFMS?": ("PFMS కి కొత్తా?", "PFMS में नए हैं?"),
"Create an account": ("ఖాతా సృష్టించండి", "खाता बनाएँ"),
"Create your account": ("మీ ఖాతాను సృష్టించండి", "अपना खाता बनाएँ"),
"Add an email, a mobile number, or both. You can use either one to sign in.": ("ఇమెయిల్, మొబైల్ నంబర్ లేదా రెండూ జోడించండి. సైన్ ఇన్ చేయడానికి ఏదైనా ఒకటి వాడవచ్చు.", "ईमेल, मोबाइल नंबर या दोनों जोड़ें। साइन इन के लिए कोई भी एक उपयोग कर सकते हैं।"),
"Email address": ("ఇమెయిల్ చిరునామా", "ईमेल पता"),
"Mobile number": ("మొబైల్ నంబర్", "मोबाइल नंबर"),
"Confirm password": ("పాస్‌వర్డ్ నిర్ధారించండి", "पासवर्ड की पुष्टि करें"),
"Create account": ("ఖాతా సృష్టించండి", "खाता बनाएँ"),
"Already have an account?": ("ఇప్పటికే ఖాతా ఉందా?", "पहले से खाता है?"),
"Show password": ("పాస్‌వర్డ్ చూపించు", "पासवर्ड दिखाएँ"),
"Hide password": ("పాస్‌వర్డ్ దాచు", "पासवर्ड छिपाएँ"),
"optional": ("ఐచ్ఛికం", "वैकल्पिक"),
"Forgot your password?": ("పాస్‌వర్డ్ మర్చిపోయారా?", "क्या आप पासवर्ड भूल गए?"),
"Send reset link": ("రీసెట్ లింక్ పంపండి", "रीसेट लिंक भेजें"),
"Back to sign in": ("సైన్ ఇన్‌కు తిరిగి వెళ్ళండి", "साइन इन पर वापस जाएँ"),
"The email, mobile number or password is incorrect.": ("ఇమెయిల్, మొబైల్ నంబర్ లేదా పాస్‌వర్డ్ తప్పు.", "ईमेल, मोबाइल नंबर या पासवर्ड गलत है।"),
"Too many failed attempts. Please wait 15 minutes and try again.": ("చాలా విఫల ప్రయత్నాలు. దయచేసి 15 నిమిషాలు వేచి ఉండి మళ్లీ ప్రయత్నించండి.", "बहुत अधिक असफल प्रयास। कृपया 15 मिनट प्रतीक्षा करें और फिर प्रयास करें।"),
"An account with this email already exists.": ("ఈ ఇమెయిల్‌తో ఖాతా ఇప్పటికే ఉంది.", "इस ईमेल से खाता पहले से मौजूद है।"),
"An account with this mobile number already exists.": ("ఈ మొబైల్ నంబర్‌తో ఖాతా ఇప్పటికే ఉంది.", "इस मोबाइल नंबर से खाता पहले से मौजूद है।"),
"The two passwords do not match.": ("రెండు పాస్‌వర్డ్‌లు సరిపోలలేదు.", "दोनों पासवर्ड मेल नहीं खाते।"),
}

PH = re.compile(r"%\(\w+\)s|%%")
bad = [k for k, v in TR.items() for t in v if sorted(PH.findall(k)) != sorted(PH.findall(t))]
if bad:
    sys.exit("Placeholder mismatch in: " + "; ".join(bad))


def esc(text):
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def write_po(path, lang, messages):
    lines = ['msgid ""', 'msgstr ""', '"Project-Id-Version: PFMS\\n"', '"Content-Type: text/plain; charset=UTF-8\\n"',
             f'"Language: {lang}\\n"', '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"', ""]
    for en, tr in messages.items():
        lines += [f'msgid "{esc(en)}"', f'msgstr "{esc(tr)}"', ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_mo(path, messages):
    header = f"Project-Id-Version: PFMS\nContent-Type: text/plain; charset=UTF-8\nLanguage: {path.parts[-3]}\nPlural-Forms: nplurals=2; plural=(n != 1);\n"
    entries = {"": header, **messages}
    keys = sorted(entries)
    ids = strs = b""
    offsets = []
    for key in keys:
        kb, vb = key.encode("utf-8"), entries[key].encode("utf-8")
        offsets.append((len(ids), len(kb), len(strs), len(vb)))
        ids += kb + b"\0"
        strs += vb + b"\0"
    keystart = 7 * 4 + 16 * len(keys)
    valuestart = keystart + len(ids)
    koffsets, voffsets = [], []
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1 + keystart]
        voffsets += [l2, o2 + valuestart]
    data = struct.pack("Iiiiiii", 0x950412DE, 0, len(keys), 7 * 4, 7 * 4 + len(keys) * 8, 0, 0)
    data += array.array("i", koffsets + voffsets).tobytes() + ids + strs
    path.write_bytes(data)


for index, lang in ((0, "te"), (1, "hi")):
    folder = ROOT / "locale" / lang / "LC_MESSAGES"
    folder.mkdir(parents=True, exist_ok=True)
    messages = {en: pair[index] for en, pair in TR.items()}
    write_po(folder / "django.po", lang, messages)
    write_mo(folder / "django.mo", messages)
    print(f"[ok] locale/{lang}: {len(messages)} messages (django.po + django.mo)")

(ROOT / "core/tests.py").write_text(r'''
import gettext as gettext_module
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import translation


class TranslationTests(SimpleTestCase):
    def test_catalogs_are_compiled_and_loaded(self):
        for lang in ("te", "hi"):
            with translation.override(lang):
                for text in ("Home", "Sign in", "Payment timeline"):
                    self.assertNotEqual(translation.gettext(text), text, (lang, text))

    def test_notification_text_keeps_placeholders(self):
        with translation.override("hi"):
            text = translation.gettext("%(title)s is due in %(days)s days") % {"title": "किराया", "days": 3}
        self.assertIn("किराया", text)
        self.assertIn("3", text)

    def test_compiled_files_exist_and_are_valid(self):
        for lang in ("te", "hi"):
            path = Path(settings.BASE_DIR) / "locale" / lang / "LC_MESSAGES" / "django.mo"
            with path.open("rb") as handle:
                catalog = gettext_module.GNUTranslations(handle)
            self.assertEqual(catalog.gettext("Home") != "Home", True)


class LanguagePageTests(TestCase):
    def test_login_page_in_hindi_and_telugu(self):
        for lang, word in (("hi", "साइन इन"), ("te", "సైన్ ఇన్")):
            response = self.client.get(reverse("accounts:login"), HTTP_ACCEPT_LANGUAGE=lang)
            self.assertContains(response, f'lang="{lang}"')
            self.assertContains(response, word)
            self.assertNotContains(response, "Welcome back")

    def test_english_is_the_default(self):
        self.assertContains(self.client.get(reverse("accounts:login")), "Welcome back")
''', encoding="utf-8")
print("[ok] wrote core/tests.py")

for title, args in (("system check", ["check"]), ("full test suite", ["test"])):
    print(f"\n--- {title} ---")
    result = subprocess.run([sys.executable, "manage.py", *args], capture_output=True, text=True)
    print((result.stdout + result.stderr).strip()[-9000:])
    if result.returncode != 0:
        print(f"\nRESULT: FAILED at '{title}'. Paste this output.")
        sys.exit(1)
print("\nRESULT: PASSED (catalogs built, full test suite succeeded)")
