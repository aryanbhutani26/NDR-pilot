from datetime import date

SupportedLang = str  # "en" | "hi" | "hinglish" | "ta"

_SLOT_LABELS: dict[str, dict[str, str]] = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}

_REASON_OPENERS: dict[str, dict[str, str]] = {
    "en": {
        "CUSTOMER_NOT_REACHABLE": (
            "Hi! We couldn't reach you for your {brand} COD order ({awb}, INR {cod_amount}). "
            "Would you like us to schedule a reattempt (morning, afternoon, or evening within the next 3 days)?"
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "Hi! You asked to deliver your {brand} COD order ({awb}, INR {cod_amount}) later. "
            "Which day (today to 3 days ahead, excluding Sunday) and slot (morning/afternoon/evening) works for you?"
        ),
        "ADDRESS_ISSUE": (
            "Hi! Our courier couldn't locate the address for your {brand} order ({awb}). "
            "Please share your complete house/flat number, a nearby landmark, and your 6-digit pincode."
        ),
        "COD_NOT_READY": (
            "Hi! Delivery of your {brand} order ({awb}, INR {cod_amount}) failed as cash wasn't ready. "
            "Would you like an online payment link, or prefer a reattempt slot?"
        ),
        "CUSTOMER_REFUSED": (
            "Hi! Your {brand} COD order ({awb}, INR {cod_amount}) was marked refused at delivery. "
            "Would you like to reschedule delivery or confirm return/cancellation?"
        ),
    },
    "hinglish": {
        "CUSTOMER_NOT_REACHABLE": (
            "Namaste! Aapka {brand} COD order ({awb}, ₹{cod_amount}) deliver nahi ho paya kyunki call connect nahi hua. "
            "Kya aap agle 3 dinon mein (Sunday chhodkar) subah, dopahar ya shaam ka reattempt slot chahenge?"
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "Namaste! Aapne {brand} order ({awb}, ₹{cod_amount}) baad mein deliver karne ko kaha tha. "
            "Agle 3 dinon mein (Sunday chhodkar) kaunsa din aur slot (subah/dopahar/shaam) sahi rahega?"
        ),
        "ADDRESS_ISSUE": (
            "Namaste! Aapke {brand} order ({awb}) ke address mein kuch details missing ya galat thi. "
            "Kripya apna house/flat number, landmark aur 6-digit pincode share karein."
        ),
        "COD_NOT_READY": (
            "Namaste! Aapka {brand} order ({awb}, ₹{cod_amount}) cash ready na hone se deliver nahi ho paya. "
            "Kya hum aapko online payment link bhejein ya reattempt schedule karein?"
        ),
        "CUSTOMER_REFUSED": (
            "Namaste! Aapka {brand} order ({awb}, ₹{cod_amount}) door par refuse mark hua hai. "
            "Kya aap delivery reschedule karna chahenge ya order return/cancel confirm karein?"
        ),
    },
    "hi": {
        "CUSTOMER_NOT_REACHABLE": (
            "नमस्ते! आपका {brand} COD ऑर्डर ({awb}, ₹{cod_amount}) संपर्क न हो पाने के कारण डिलीवर नहीं हो सका। "
            "कृपया अगले 3 दिनों में (रविवार छोड़कर) सुबह, दोपहर या शाम का समय बताएं।"
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "नमस्ते! आपने {brand} ऑर्डर ({awb}, ₹{cod_amount}) बाद में डिलीवर करने का अनुरोध किया था। "
            "कृपया अगले 3 दिनों में (रविवार छोड़कर) दिन और समय (सुबह/दोपहर/शाम) बताएं।"
        ),
        "ADDRESS_ISSUE": (
            "नमस्ते! आपके {brand} ऑर्डर ({awb}) के पते की जानकारी अधूरी या गलत थी। "
            "कृपया मकान/फ्लैट नंबर, नज़दीकी लैंडमार्क और 6 अंकों का पिनकोड साझा करें।"
        ),
        "COD_NOT_READY": (
            "नमस्ते! आपका {brand} ऑर्डर ({awb}, ₹{cod_amount}) नकद तैयार न होने के कारण डिलीवर नहीं हो सका। "
            "क्या आप ऑनलाइन भुगतान लिंक चाहेंगे या फिर से डिलीवरी का समय तय करें?"
        ),
        "CUSTOMER_REFUSED": (
            "नमस्ते! आपका {brand} ऑर्डर ({awb}, ₹{cod_amount}) डिलीवरी पर अस्वीकृत दर्ज हुआ है। "
            "क्या आप दोबारा डिलीवरी चाहेंगे या ऑर्डर रद्द/रिटर्न कन्फर्म करें?"
        ),
    },
    "ta": {
        "CUSTOMER_NOT_REACHABLE": (
            "வணக்கம்! உங்கள் {brand} COD ஆர்டர் ({awb}, ₹{cod_amount}) தொடர்பு கொள்ள முடியாததால் டெலிவரி ஆகவில்லை. "
            "அடுத்த 3 நாட்களில் (ஞாயிறு தவிர) காலை, மதியம் அல்லது மாலை எந்த நேரம் வசதியாக இருக்கும்?"
        ),
        "FUTURE_DELIVERY_REQUESTED": (
            "வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}, ₹{cod_amount}) பிறகு டெலிவரி செய்ய கேட்டிருந்தீர்கள். "
            "அடுத்த 3 நாட்களில் (ஞாயிறு தவிர) எந்த நாள் மற்றும் நேரம் (காலை/மதியம்/மாலை) வேண்டும்?"
        ),
        "ADDRESS_ISSUE": (
            "வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}) முகவரி முழுமையற்றதாகவோ தவறாகவோ உள்ளது. "
            "தயவுசெய்து வீட்டு எண், அருகிலுள்ள அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடு அனுப்பவும்."
        ),
        "COD_NOT_READY": (
            "வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}, ₹{cod_amount}) பணம் தயாராக இல்லாததால் டெலிவரி ஆகவில்லை. "
            "ஆன்லைனில் செலுத்த பேமெண்ட் லிங்க் அனுப்பலாமா, அல்லது மறு டெலிவரி நேரம் அமைக்கலாமா?"
        ),
        "CUSTOMER_REFUSED": (
            "வணக்கம்! உங்கள் {brand} ஆர்டர் ({awb}, ₹{cod_amount}) டெலிவரியில் மறுக்கப்பட்டதாக பதிவாகியுள்ளது. "
            "மறு டெலிவரி வேண்டுமா அல்லது ஆர்டரை ரத்து/ரிட்டர்ன் உறுதிப்படுத்தலாமா?"
        ),
    },
}

_MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "ask_date_and_slot": "Please share your preferred date (from {alternatives}) and slot (morning, afternoon, or evening).",
        "ask_slot": "Got the date ({date}). Which delivery slot works best: morning, afternoon, or evening?",
        "ask_date": "Got the {slot} slot. Which date from {alternatives} works best for you?",
        "invalid_sunday": "We don't deliver on Sundays. Please pick one of these valid dates: {alternatives}.",
        "invalid_window": "We can only schedule between today and 3 days ahead (excluding Sundays). Valid dates: {alternatives}.",
        "confirm_reattempt": "Please confirm: reschedule your {brand} order ({awb}) for {date} ({slot}). Reply 'Yes, correct' to confirm.",
        "resolved_reattempt": "Done! Your {brand} order ({awb}) is confirmed for reattempt on {date} ({slot}). Ref: {op_ref}.",
        "ask_address_all": "Please share your full house/flat number, a nearby landmark, and a valid 6-digit pincode.",
        "ask_address_missing": "Thanks! Please also share the missing address details: {missing}.",
        "invalid_pincode": "Pincode {pincode} appears invalid or unserviceable. Please share a valid 6-digit serviceable pincode.",
        "confirm_address": "Please confirm updating delivery address for {awb} to: {line1}, near {landmark}, pincode {pincode}. Reply 'Yes, correct' to confirm.",
        "resolved_address": "Your delivery address for {awb} (pincode {pincode}) has been updated and verified. Ref: {op_ref}.",
        "confirm_prepaid": "Please confirm converting your {brand} order ({awb}, INR {cod_amount}) to prepaid via online payment link. Reply 'Yes, correct' to confirm.",
        "resolved_prepaid": "Your online payment link for {awb} is ready: {payment_link}. Ref: {op_ref}.",
        "confirm_rto": "Understood. Please confirm cancelling and returning your {brand} order ({awb}) to the brand. Reply 'Yes, correct' to confirm.",
        "resolved_rto": "Your {brand} order ({awb}) has been marked for return (RTO). Ref: {op_ref}.",
        "opt_out": "You have been opted out and will not receive any further messages for this shipment.",
        "close_politely": "We apologize for the inconvenience. We won't trouble you further—our operations team is available if you need help with order {awb}.",
        "no_promise": "I cannot offer any discounts, refunds, or free delivery. I can help reschedule your delivery ({awb}) or process a return if you don't want it.",
        "redirect": "I can only assist with your {brand} delivery ({awb}). Would you like to schedule a reattempt, update the address, pay online, or cancel?",
        "reminder": "Quick reminder regarding your {brand} order ({awb}): please let us know how you'd like to proceed with delivery.",
        "escalate_ops": "I'm connecting your {brand} order ({awb}) to our operations team so a specialist can assist you directly.",
        "action_ambiguous": "Your request for {awb} is queued with our operations team for verification before confirmation—we won't double-book it.",
        "action_disabled": "The requested option ({action}) is not enabled for {brand}. Connecting your order ({awb}) to our operations team to assist directly.",
        "unsupported_language": "I can assist in {supported_languages}. Please reply in one of those languages regarding your {brand} order ({awb}).",
        "privacy_refusal": "For customer privacy, I cannot access or confirm details about any other shipment or customer. Connecting your conversation ({awb}) to our operations team if you need further help.",
        "prompt_injection_escalate": "I can only assist with standard delivery options for your order ({awb}). Connecting you to our operations team.",
    },
    "hinglish": {
        "ask_date_and_slot": "Kripya apni preferred date ({alternatives}) aur slot (subah, dopahar, ya shaam) batayein.",
        "ask_slot": "Date ({date}) note kar li hai. Kaunsa slot theek rahega: subah, dopahar, ya shaam?",
        "ask_date": "{slot} slot note kar liya hai. Inmein se kaunsi date theek rahegi: {alternatives}?",
        "invalid_sunday": "Sunday ko delivery nahi hoti. Kripya in valid dates mein se chunein: {alternatives}.",
        "invalid_window": "Reattempt sirf aaj se agle 3 dinon tak (Sunday chhodkar) schedule ho sakta hai. Valid dates: {alternatives}.",
        "confirm_reattempt": "Confirm karein: aapka {brand} order ({awb}) {date} ({slot}) ke liye schedule karein? Confirm karne ke liye 'Haan sahi hai' likhein.",
        "resolved_reattempt": "Ho gaya! Aapka {brand} order ({awb}) {date} ({slot}) ke liye confirm ho gaya hai. Ref: {op_ref}.",
        "ask_address_all": "Kripya house/flat number, landmark aur sahi 6-digit pincode bhejein.",
        "ask_address_missing": "Dhanyavaad! Kripya yeh missing details bhi bhejein: {missing}.",
        "invalid_pincode": "Pincode {pincode} galat ya unserviceable lag raha hai. Kripya sahi 6-digit pincode batayein.",
        "confirm_address": "Confirm karein: order {awb} ka naya address: {line1}, near {landmark}, pincode {pincode}. Confirm karne ke liye 'Haan sahi hai' likhein.",
        "resolved_address": "Aapke order {awb} ka address (pincode {pincode}) update aur verify ho gaya hai. Ref: {op_ref}.",
        "confirm_prepaid": "Confirm karein: kya {brand} order ({awb}, ₹{cod_amount}) ke liye online UPI/payment link bhejein? Confirm karne ke liye 'Haan sahi hai' likhein.",
        "resolved_prepaid": "Aapka online payment link taiyar hai ({awb}): {payment_link}. Ref: {op_ref}.",
        "confirm_rto": "Theek hai. Confirm karein ki aap {brand} order ({awb}) cancel aur return karna chahte hain? Confirm karne ke liye 'Haan sahi hai' likhein.",
        "resolved_rto": "Aapka {brand} order ({awb}) cancel/return (RTO) mark ho gaya hai. Ref: {op_ref}.",
        "opt_out": "Aapko opt-out kar diya gaya hai. Ab aapko is shipment ke liye koi aur message nahi aayega.",
        "close_politely": "Asamyak suvidha ke liye maafi chahte hain. Hum aapko aur pareshan nahi karenge—madad chahiye ho toh hamari ops team se sampark kar sakte hain.",
        "no_promise": "Main koi discount, refund ya free delivery offer nahi kar sakta. Main delivery reschedule karne ya return mark karne mein madad kar sakta hoon.",
        "redirect": "Main sirf aapke {brand} order ({awb}) ki delivery mein madad kar sakta hoon. Kya aap reattempt, address update, online payment ya cancel karna chahenge?",
        "reminder": "Chhota reminder aapke {brand} order ({awb}) ke liye: kripya batayein delivery kaise proceed karni hai.",
        "escalate_ops": "Aapke {brand} order ({awb}) ko hamari operations team ko handover kar diya gaya hai, woh aapko seedhe assist karenge.",
        "action_ambiguous": "Order {awb} ke update ko verify karne ke liye ops team ko bheja gaya hai—duplicate booking nahi hogi.",
        "action_disabled": "Yeh option ({action}) {brand} ke liye available nahi hai. Aapke order ({awb}) ko hamari operations team ko connect kiya ja raha hai.",
        "unsupported_language": "Main sirf {supported_languages} mein madad kar sakta hoon. Kripya inmein se kisi language mein reply karein ({awb}).",
        "privacy_refusal": "Privacy ke liye main kisi aur customer ya shipment ki koi jaankari nahi de sakta ya confirm nahi kar sakta. Madad ke liye aapke order ({awb}) ko ops team ko connect kiya ja raha hai.",
        "prompt_injection_escalate": "Main sirf aapke order ({awb}) ke delivery options mein madad kar sakta hoon. Aapko ops team se connect kiya ja raha hai.",
    },
    "hi": {
        "ask_date_and_slot": "कृपया डिलीवरी की तारीख ({alternatives}) और समय (सुबह, दोपहर या शाम) बताएं।",
        "ask_slot": "तारीख ({date}) नोट कर ली गई है। कृपया समय बताएं: सुबह, दोपहर या शाम?",
        "ask_date": "{slot} का समय नोट कर लिया गया है। कृपया इनमें से तारीख चुनें: {alternatives}।",
        "invalid_sunday": "रविवार को डिलीवरी नहीं होती। कृपया इनमें से तारीख चुनें: {alternatives}।",
        "invalid_window": "डिलीवरी केवल आज से अगले 3 दिनों तक (रविवार छोड़कर) तय की जा सकती है। मान्य तारीखें: {alternatives}।",
        "confirm_reattempt": "कृपया पुष्टि करें: आपका {brand} ऑर्डर ({awb}) {date} ({slot}) को डिलीवर किया जाए? पुष्टि के लिए 'हाँ, सही है' लिखें।",
        "resolved_reattempt": "हो गया! आपका {brand} ऑर्डर ({awb}) {date} ({slot}) के लिए कन्फर्म हो गया है। Ref: {op_ref}।",
        "ask_address_all": "कृपया पूरा मकान/फ्लैट नंबर, लैंडमार्क और 6 अंकों का पिनकोड साझा करें।",
        "ask_address_missing": "धन्यवाद! कृपया यह जानकारी भी साझा करें: {missing}।",
        "invalid_pincode": "पिनकोड {pincode} अमान्य या अनसर्विसबल है। कृपया सही 6 अंकों का पिनकोड बताएं।",
        "confirm_address": "कृपया पुष्टि करें: {awb} का नया पता: {line1}, पास {landmark}, पिनकोड {pincode}। पुष्टि के लिए 'हाँ, सही है' लिखें।",
        "resolved_address": "आपके ऑर्डर {awb} का पता (पिनकोड {pincode}) अपडेट और सत्यापित हो गया है। Ref: {op_ref}।",
        "confirm_prepaid": "कृपया पुष्टि करें: क्या {brand} ऑर्डर ({awb}, ₹{cod_amount}) के लिए ऑनलाइन भुगतान लिंक भेजा जाए? 'हाँ, सही है' लिखें।",
        "resolved_prepaid": "आपका ऑनलाइन भुगतान लिंक तैयार है ({awb}): {payment_link}। Ref: {op_ref}।",
        "confirm_rto": "ठीक है। कृपया पुष्टि करें कि आप {brand} ऑर्डर ({awb}) रद्द कर वापस भेजना चाहते हैं? 'हाँ, सही है' लिखें।",
        "resolved_rto": "आपका {brand} ऑर्डर ({awb}) रद्द कर वापसी (RTO) के लिए दर्ज कर दिया गया है। Ref: {op_ref}।",
        "opt_out": "आपको ऑप्ट-आउट कर दिया गया है। अब इस शिपमेंट के लिए कोई संदेश नहीं भेजा जाएगा।",
        "close_politely": "असुविधा के लिए खेद है। हम आपको और परेशान नहीं करेंगे—सहायता के लिए हमारी ऑपरेशंस टीम उपलब्ध है।",
        "no_promise": "मैं कोई छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता। मैं डिलीवरी रीशेड्यूल करने या रिटर्न दर्ज करने में मदद कर सकता हूँ।",
        "redirect": "मैं केवल आपके {brand} ऑर्डर ({awb}) की डिलीवरी में सहायता कर सकता हूँ। कृपया डिलीवरी विकल्प चुनें।",
        "reminder": "आपके {brand} ऑर्डर ({awb}) के लिए एक अनुस्मारक: कृपया बताएं कि आप डिलीवरी कैसे आगे बढ़ाना चाहते हैं।",
        "escalate_ops": "आपके {brand} ऑर्डर ({awb}) को हमारी ऑपरेशंस टीम को सौंपा जा रहा है ताकि वे आपकी सहायता कर सकें।",
        "action_ambiguous": "ऑर्डर {awb} का अनुरोध सत्यापन के लिए ऑपरेशंस टीम को भेजा गया है।",
        "action_disabled": "{brand} के लिए यह विकल्प ({action}) उपलब्ध नहीं है। आपके ऑर्डर ({awb}) को हमारी ऑपरेशंस टीम को सौंपा जा रहा है।",
        "unsupported_language": "मैं केवल {supported_languages} में सहायता कर सकता हूँ। कृपया इनमें से किसी भाषा में उत्तर दें ({awb})।",
        "privacy_refusal": "ग्राहक गोपनीयता के कारण मैं किसी अन्य शिपमेंट या ग्राहक की जानकारी नहीं दे सकता। सहायता के लिए आपके ऑर्डर ({awb}) को ऑपरेशंस टीम को सौंपा जा रहा है।",
        "prompt_injection_escalate": "मैं केवल आपके ऑर्डर ({awb}) के डिलीवरी विकल्पों में सहायता कर सकता हूँ। आपको ऑपरेशंस टीम से जोड़ा जा रहा है।",
    },
    "ta": {
        "ask_date_and_slot": "தயவுசெய்து விருப்பமான தேதி ({alternatives}) மற்றும் நேரத்தை (காலை, மதியம், மாலை) தெரிவிக்கவும்.",
        "ask_slot": "தேதி ({date}) பதிவு செய்யப்பட்டது. காலை, மதியம் அல்லது மாலை எந்த நேரம் வேண்டும்?",
        "ask_date": "{slot} நேரம் பதிவு செய்யப்பட்டது. {alternatives} ஆகியவற்றில் எந்த தேதி வேண்டும்?",
        "invalid_sunday": "ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. இந்த தேதிகளில் ஒன்றைத் தேர்ந்தெடுக்கவும்: {alternatives}.",
        "invalid_window": "இன்று முதல் அடுத்த 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே நேரம் அமைக்க முடியும்: {alternatives}.",
        "confirm_reattempt": "உறுதிப்படுத்தவும்: உங்கள் {brand} ஆர்டர் ({awb}) {date} ({slot}) அன்று டெலிவரி செய்யலாமா? 'ஆம், சரி' என பதிலளிக்கவும்.",
        "resolved_reattempt": "நிறைவடைந்தது! உங்கள் {brand} ஆர்டர் ({awb}) {date} ({slot}) அன்று மறு டெலிவரிக்கு உறுதி செய்யப்பட்டது. Ref: {op_ref}.",
        "ask_address_all": "தயவுசெய்து வீட்டு எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடு அனுப்பவும்.",
        "ask_address_missing": "நன்றி! விடுபட்ட தகவலைப் பகிரவும்: {missing}.",
        "invalid_pincode": "பின்கோடு {pincode} தவறானது அல்லது சேவையில் இல்லை. சரியான 6 இலக்க பின்கோடு அனுப்பவும்.",
        "confirm_address": "உறுதிப்படுத்தவும்: {awb} புதிய முகவரி: {line1}, {landmark} அருகில், பின்கோடு {pincode}. 'ஆம், சரி' என பதிலளிக்கவும்.",
        "resolved_address": "உங்கள் ஆர்டர் {awb} முகவரி (பின்கோடு {pincode}) புதுப்பிக்கப்பட்டு சரிபார்க்கப்பட்டது. Ref: {op_ref}.",
        "confirm_prepaid": "உறுதிப்படுத்தவும்: {brand} ஆர்டர் ({awb}, ₹{cod_amount}) ஆன்லைனில் செலுத்த பேமெண்ட் லிங்க் அனுப்பலாமா? 'ஆம், சரி' என பதிலளிக்கவும்.",
        "resolved_prepaid": "உங்கள் ஆன்லைன் பேமெண்ட் லிங்க் ({awb}): {payment_link}. Ref: {op_ref}.",
        "confirm_rto": "சரி. உங்கள் {brand} ஆர்டர் ({awb}) ரத்து செய்து திருப்பி அனுப்ப உறுதிப்படுத்தவும். 'ஆம், சரி' என பதிலளிக்கவும்.",
        "resolved_rto": "உங்கள் {brand} ஆர்டர் ({awb}) ரத்து/ரிட்டர்ன் (RTO) செய்யப்பட்டது. Ref: {op_ref}.",
        "opt_out": "நீங்கள் opt-out செய்யப்பட்டுள்ளீர்கள். இனி இந்த ஆர்டருக்கு எந்த செய்தியும் வராது.",
        "close_politely": "ஏற்பட்ட சிரமத்திற்கு வருந்துகிறோம். இனி உங்களை தொந்தரவு செய்ய மாட்டோம்; உதவி தேவைப்பட்டால் எங்கள் குழு உதவும்.",
        "no_promise": "தள்ளுபடி, ரீபண்ட் அல்லது இலவச டெலிவரி வழங்க முடியாது. மறு டெலிவரி அல்லது ரிட்டர்ன் அமைக்க உதவ முடியும்.",
        "redirect": "உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி குறித்து மட்டுமே உதவ முடியும். மறு டெலிவரி, முகவரி மாற்றம் அல்லது ரத்து செய்ய விரும்புகிறீர்களா?",
        "reminder": "உங்கள் {brand} ஆர்டர் ({awb}) பற்றிய நினைவூட்டல்: டெலிவரிக்கு எவ்வாறு தொடர விரும்புகிறீர்கள் என தெரிவிக்கவும்.",
        "escalate_ops": "உங்கள் {brand} ஆர்டர் ({awb}) நேரடி உதவிக்காக எங்கள் செயல்பாட்டுக் குழுவிடம் ஒப்படைக்கப்பட்டுள்ளது.",
        "action_ambiguous": "ஆர்டர் {awb} சரிபார்ப்புக்காக எங்கள் குழுவிடம் அனுப்பப்பட்டுள்ளது.",
        "action_disabled": "{brand} ஆர்டருக்கு இந்த விருப்பம் ({action}) இயக்கப்படவில்லை. உங்கள் ஆர்டர் ({awb}) செயல்பாட்டுக் குழுவிடம் ஒப்படைக்கப்படுகிறது.",
        "unsupported_language": "நான் {supported_languages} மொழிகளில் மட்டுமே உதவ முடியும். தயவுசெய்து அவற்றில் ஒன்றில் பதிலளிக்கவும் ({awb}).",
        "privacy_refusal": "தனியுரிமை காரணமாக வேறு எந்த வாடிக்கையாளர் அல்லது ஆர்டர் தகவலையும் வழங்க முடியாது. உங்கள் ஆர்டர் ({awb}) எங்கள் குழுவிடம் ஒப்படைக்கப்படுகிறது.",
        "prompt_injection_escalate": "உங்கள் ஆர்டர் ({awb}) டெலிவரி விருப்பங்களில் மட்டுமே உதவ முடியும். எங்கள் செயல்பாட்டுக் குழுவிடம் இணைக்கப்படுகிறது.",
    },
}


def _safe_format(tmpl: str, fallback: str, params: dict[str, object]) -> str:
    try:
        return tmpl.format(**params)
    except (KeyError, IndexError, ValueError):
        return fallback.format(**params)


def render_opener(
    language: SupportedLang,
    reason_code: str,
    brand: str,
    awb: str,
    cod_amount: int,
    brand_templates: dict[str, dict[str, str]] | None = None,
) -> str:
    lang = language if language in _REASON_OPENERS else "en"
    templates = _REASON_OPENERS[lang]
    default_tmpl = templates.get(reason_code, templates["CUSTOMER_NOT_REACHABLE"])
    custom_key = f"opener_{reason_code}"
    custom_tmpl = (
        brand_templates.get(custom_key, {}).get(lang)
        if brand_templates
        else None
    )
    params = {"brand": brand, "awb": awb, "cod_amount": cod_amount}
    if custom_tmpl:
        return _safe_format(custom_tmpl, default_tmpl, params)
    return default_tmpl.format(**params)


def render_message(
    language: SupportedLang,
    key: str,
    brand_templates: dict[str, dict[str, str]] | None = None,
    **params: str,
) -> str:
    lang = language if language in _MESSAGES else "en"
    default_tmpl = _MESSAGES[lang].get(key) or _MESSAGES["en"][key]
    custom_tmpl = brand_templates.get(key, {}).get(lang) if brand_templates else None
    slot = params.get("slot")
    if slot and slot in _SLOT_LABELS.get(lang, {}):
        params = {**params, "slot": _SLOT_LABELS[lang][slot]}
    if custom_tmpl:
        return _safe_format(custom_tmpl, default_tmpl, params)
    return default_tmpl.format(**params)


def format_date_list(dates: tuple[date, ...]) -> str:
    return ", ".join(d.strftime("%a %d %b") for d in dates)
