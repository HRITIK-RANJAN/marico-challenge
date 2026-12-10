"""The ten retailer languages in the data, plus English, with their voice settings.

Every line here is written in the language's own script, because a voice for that
language reads it aloud: romanised Hindi ("Maaf kijiye") is mispronounced by a Hindi voice.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Language:
    name: str
    code: str  # BCP-47, used by browser speech APIs and speech vendors
    honorific: str  # polite suffix to use after a name
    style: str  # one-line style note for the prompt
    fallback_line: str  # said when a reply fails (model slow or down): asks them to repeat; the call goes on
    greeting: str  # scripted opening: AI disclosure + "am I speaking with {shop}?"


_KEEP_ENGLISH = "; everyday English words such as order, stock, ml are fine."

LANGUAGES = {
    lang.name: lang
    for lang in [
        Language("Hindi", "hi-IN", "ji", "Hindi in Devanagari script; everyday English words such as order, stock, "
                 "pack are fine, written in Devanagari (ऑर्डर, स्टॉक).",
                 "माफ़ कीजिए, थोड़ी तकनीकी दिक्कत आ गई। क्या आप एक बार फिर से बता सकते हैं?",
                 "नमस्ते! मैं Marico की AI सहायक {agent} बोल रही हूँ। क्या मेरी बात {shop} से हो रही है?"),
        Language("English", "en-IN", "ji", "Simple Indian English.",
                 "Sorry, I had a small technical problem. Could you please say that again?",
                 "Hello! This is {agent}, Marico's AI assistant. Am I speaking with {shop}?"),
        Language("Tamil", "ta-IN", "sir", "Spoken Tamil in Tamil script" + _KEEP_ENGLISH,
                 "மன்னிக்கவும், சிறிய தொழில்நுட்ப சிக்கல். தயவுசெய்து மீண்டும் ஒருமுறை சொல்ல முடியுமா?",
                 "வணக்கம்! நான் Marico-வின் AI உதவியாளர் {agent} பேசுகிறேன். இது {shop} தானா?"),
        Language("Gujarati", "gu-IN", "bhai", "Spoken Gujarati in Gujarati script" + _KEEP_ENGLISH,
                 "માફ કરશો, નાની ટેકનિકલ સમસ્યા આવી. કૃપા કરીને ફરી એક વાર કહેશો?",
                 "નમસ્તે! હું Marico ની AI સહાયક {agent} બોલું છું. શું હું {shop} સાથે વાત કરી રહી છું?"),
        Language("Marathi", "mr-IN", "saheb", "Spoken Marathi in Devanagari script" + _KEEP_ENGLISH,
                 "माफ करा, थोडी तांत्रिक अडचण आली. कृपया पुन्हा एकदा सांगाल का?",
                 "नमस्कार! मी Marico ची AI सहाय्यक {agent} बोलत आहे. मी {shop} शी बोलत आहे का?"),
        Language("Telugu", "te-IN", "garu", "Spoken Telugu in Telugu script" + _KEEP_ENGLISH,
                 "క్షమించండి, చిన్న సాంకేతిక సమస్య. దయచేసి మళ్లీ ఒకసారి చెప్పగలరా?",
                 "నమస్కారం! నేను Marico AI సహాయకురాలు {agent} మాట్లాడుతున్నాను. ఇది {shop} నా?"),
        Language("Kannada", "kn-IN", "avare", "Spoken Kannada in Kannada script" + _KEEP_ENGLISH,
                 "ಕ್ಷಮಿಸಿ, ಸಣ್ಣ ತಾಂತ್ರಿಕ ಸಮಸ್ಯೆ. ದಯವಿಟ್ಟು ಇನ್ನೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?",
                 "ನಮಸ್ಕಾರ! ನಾನು Marico ನ AI ಸಹಾಯಕಿ {agent} ಮಾತನಾಡುತ್ತಿದ್ದೇನೆ. ಇದು {shop} ನಾ?"),
        Language("Malayalam", "ml-IN", "chetta", "Spoken Malayalam in Malayalam script" + _KEEP_ENGLISH,
                 "ക്ഷമിക്കണം, ചെറിയ സാങ്കേതിക പ്രശ്നം. ദയവായി ഒരിക്കൽ കൂടി പറയാമോ?",
                 "നമസ്കാരം! ഞാൻ Marico യുടെ AI സഹായി {agent} ആണ്. ഇത് {shop} ആണോ?"),
        Language("Bengali", "bn-IN", "dada", "Spoken Bengali in Bengali script" + _KEEP_ENGLISH,
                 "দুঃখিত, একটু প্রযুক্তিগত সমস্যা হয়েছে। আপনি কি আর একবার বলবেন?",
                 "নমস্কার! আমি Marico-র AI সহকারী {agent} বলছি। আমি কি {shop}-এর সঙ্গে কথা বলছি?"),
        Language("Odia", "or-IN", "bhai", "Spoken Odia in Odia script" + _KEEP_ENGLISH,
                 "କ୍ଷମା କରିବେ, ଟିକେ ଟେକ୍ନିକାଲ ସମସ୍ୟା ହେଲା। ଦୟାକରି ଆଉ ଥରେ କହିବେ କି?",
                 "ନମସ୍କାର! ମୁଁ Marico ର AI ସହାୟିକା {agent} କହୁଛି। ମୁଁ କ'ଣ {shop} ସହ କଥା ହେଉଛି?"),
        Language("Assamese", "as-IN", "deuta", "Spoken Assamese in Assamese script" + _KEEP_ENGLISH,
                 "দুখিত, অলপ কাৰিকৰী সমস্যা হ'ল। অনুগ্ৰহ কৰি আকৌ এবাৰ ক'বনে?",
                 "নমস্কাৰ! মই Marico ৰ AI সহায়ক {agent} কৈছোঁ। মই {shop}ৰ সৈতে কথা পাতিছোঁনে?"),
    ]
}


# Said straight away while the agent works out a slow reply, as a person would ("जी, एक सेकंड।"). Several per
# language, used in turn, and never on two turns in a row, so it doesn't sound like a recording. The audio is made once per
# language and reused, so it plays instantly. None of them asks anything: the real reply always follows.
FILLERS = {
    "Hindi": ["जी, एक सेकंड।", "अच्छा, देखती हूँ।", "जी, बस एक मिनट।", "जी, एक सेकंड, बस देख के बताती हूँ।",
              "जी हाँ, अभी तुरंत देखती हूँ।", "रुकिएगा, देख के बताती हूँ।", "ठीक है, इन्वेंट्री देख के बताती हूँ।"],
    "English": ["Sure, one moment.", "Okay, let me check.", "Alright, just a second.", "Let me check and tell you.",
                "One second, checking the stock."],
    "Tamil": ["சரி, ஒரு நிமிடம்.", "சரி, பார்க்கிறேன்.", "ஒரு நொடி.", "பார்த்துச் சொல்கிறேன்.", "ஸ்டாக் பார்த்துச் சொல்கிறேன்."],
    "Gujarati": ["હા, એક સેકન્ડ.", "સારું, જોઉં છું.", "બસ એક મિનિટ.", "જોઈને કહું છું.", "સ્ટોક જોઈને કહું છું."],
    "Marathi": ["हो, एक सेकंद.", "बरं, बघते.", "फक्त एक मिनिट.", "बघून सांगते.", "स्टॉक बघून सांगते."],
    "Telugu": ["సరే, ఒక్క నిమిషం.", "సరే, చూస్తాను.", "ఒక్క క్షణం.", "చూసి చెప్తాను.", "స్టాక్ చూసి చెప్తాను."],
    "Kannada": ["ಸರಿ, ಒಂದು ನಿಮಿಷ.", "ಸರಿ, ನೋಡುತ್ತೇನೆ.", "ಒಂದು ಕ್ಷಣ.", "ನೋಡಿ ಹೇಳುತ್ತೇನೆ.", "ಸ್ಟಾಕ್ ನೋಡಿ ಹೇಳುತ್ತೇನೆ."],
    "Malayalam": ["ശരി, ഒരു നിമിഷം.", "ശരി, നോക്കട്ടെ.", "ഒരു മിനിറ്റ്.", "നോക്കിയിട്ട് പറയാം.", "സ്റ്റോക്ക് നോക്കിയിട്ട് പറയാം."],
    "Bengali": ["আচ্ছা, এক সেকেন্ড।", "আচ্ছা, দেখছি।", "এক মিনিট।", "দেখে বলছি।", "স্টক দেখে বলছি।"],
    "Odia": ["ହଁ, ଗୋଟେ ସେକେଣ୍ଡ।", "ଆଚ୍ଛା, ଦେଖୁଛି।", "ଗୋଟେ ମିନିଟ୍।", "ଦେଖି କହୁଛି।", "ଷ୍ଟକ୍ ଦେଖି କହୁଛି।"],
    "Assamese": ["হয়, এক ছেকেণ্ড।", "বাৰু, চাওঁ।", "এক মিনিট।", "চাই কওঁ।", "ষ্টক চাই কওঁ।"],
}


# Said when the model has failed several replies in a row: a person from the sales team takes over and calls back.
HANDOVER_LINES = {
    "Hindi": "माफ़ कीजिए, थोड़ी तकनीकी दिक्कत आ गई है। हमारी टीम से कोई आपको थोड़ी देर में दोबारा कॉल करेगा।",
    "English": "Sorry, I am facing a technical problem. Someone from our team will call you back shortly.",
    "Tamil": "மன்னிக்கவும், சிறிய தொழில்நுட்ப சிக்கல். எங்கள் குழுவிலிருந்து ஒருவர் சிறிது நேரத்தில் உங்களை அழைப்பார்.",
    "Gujarati": "માફ કરશો, નાની ટેકનિકલ સમસ્યા છે. અમારી ટીમમાંથી કોઈ થોડી વારમાં તમને ફરી ફોન કરશે.",
    "Marathi": "माफ करा, थोडी तांत्रिक अडचण आहे. आमच्या टीममधून कोणीतरी थोड्या वेळाने तुम्हाला पुन्हा फोन करेल.",
    "Telugu": "క్షమించండి, చిన్న సాంకేతిక సమస్య. మా బృందం నుండి ఒకరు కొద్దిసేపట్లో మీకు మళ్లీ కాల్ చేస్తారు.",
    "Kannada": "ಕ್ಷಮಿಸಿ, ಸಣ್ಣ ತಾಂತ್ರಿಕ ಸಮಸ್ಯೆ. ನಮ್ಮ ತಂಡದಿಂದ ಯಾರಾದರೂ ಸ್ವಲ್ಪ ಸಮಯದಲ್ಲಿ ನಿಮಗೆ ಮತ್ತೆ ಕರೆ ಮಾಡುತ್ತಾರೆ.",
    "Malayalam": "ക്ഷമിക്കണം, ചെറിയ സാങ്കേതിക പ്രശ്നം. ഞങ്ങളുടെ ടീമിൽ നിന്ന് ഒരാൾ കുറച്ച് കഴിഞ്ഞ് നിങ്ങളെ വീണ്ടും വിളിക്കും.",
    "Bengali": "দুঃখিত, একটু প্রযুক্তিগত সমস্যা হচ্ছে। আমাদের টিমের কেউ একটু পরে আপনাকে আবার ফোন করবেন।",
    "Odia": "କ୍ଷମା କରିବେ, ଟେକ୍ନିକାଲ ସମସ୍ୟା ହେଉଛି। ଆମ ଟିମ୍‌ରୁ କେହି କିଛି ସମୟ ପରେ ଆପଣଙ୍କୁ ପୁଣି ଫୋନ କରିବେ।",
    "Assamese": "দুখিত, অলপ কাৰিকৰী সমস্যা হৈছে। আমাৰ দলৰ কোনোবাই অলপ পিছত আপোনাক আকৌ ফোন কৰিব।",
}


def get_language(name: str) -> Language:
    """Language by name, falling back to Hindi for anything unknown."""
    return LANGUAGES.get(name, LANGUAGES["Hindi"])
