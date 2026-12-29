"""Multilingual deterministic response templates (English, Hindi, Hinglish).

Customer utterances are always preserved verbatim in `transcript_turns`.
These templates control only the system/agent responses so the customer hears
or reads replies in their detected language.
"""

from __future__ import annotations

SUPPORTED_TEMPLATE_LANGS = ("en", "hi", "hinglish")

TEMPLATES: dict[str, dict[str, str]] = {
    "confirm_follow_up": {
        "en": (
            "Thank you for confirming. Before we wrap up, could you share your "
            "appliance problem, a nearby landmark, and confirm your preferred time?"
        ),
        "hi": (
            "पुष्टि करने के लिए धन्यवाद। कृपया अपने उपकरण की समस्या, पास का लैंडमार्क "
            "और पसंदीदा समय बताएं।"
        ),
        "hinglish": (
            "Confirm karne ke liye shukriya. Please apne appliance ki problem, "
            "paas ka landmark aur preferred time bata dijiye."
        ),
    },
    "reschedule_follow_up": {
        "en": (
            "Sure, let's reschedule. Please tell me your preferred date and exact slot "
            "(SLOT_1 09:00-11:00, SLOT_2 11:30-13:30, SLOT_3 14:30-16:30, or SLOT_4 17:00-19:00), "
            "plus any appliance issue or landmark updates."
        ),
        "hi": (
            "ज़रूर, आइए समय बदलते हैं। कृपया पसंदीदा तारीख और सटीक स्लॉट "
            "(SLOT_1 09:00-11:00, SLOT_2 11:30-13:30, SLOT_3 14:30-16:30, या SLOT_4 17:00-19:00) "
            "तथा समस्या या लैंडमार्क बताएं।"
        ),
        "hinglish": (
            "Zaroor, reschedule kar dete hain. Please apni preferred date aur exact slot "
            "(SLOT_1 09:00-11:00, SLOT_2 11:30-13:30, SLOT_3 14:30-16:30, ya SLOT_4 17:00-19:00) "
            "aur koi problem ya landmark update bata dijiye."
        ),
    },
    "clarify_slot": {
        "en": (
            "Could you please choose an exact appointment slot: "
            "SLOT_1 (09:00-11:00), SLOT_2 (11:30-13:30), "
            "SLOT_3 (14:30-16:30), or SLOT_4 (17:00-19:00)?"
        ),
        "hi": (
            "कृपया एक सटीक स्लॉट चुनें: SLOT_1 (09:00-11:00), SLOT_2 (11:30-13:30), "
            "SLOT_3 (14:30-16:30), या SLOT_4 (17:00-19:00)?"
        ),
        "hinglish": (
            "Please exact slot choose kijiye: SLOT_1 (09:00-11:00), SLOT_2 (11:30-13:30), "
            "SLOT_3 (14:30-16:30), ya SLOT_4 (17:00-19:00)?"
        ),
    },
    "clarify_missing": {
        "en": "Could you please provide the missing details: {fields}?",
        "hi": "कृपया ये जानकारी दें: {fields}?",
        "hinglish": "Please ye missing details bata dijiye: {fields}?",
    },
    "clarify_generic": {
        "en": "I want to be sure I understood you correctly. Could you please clarify?",
        "hi": "कृपया अपनी बात थोड़ी और स्पष्ट करें ताकि मैं सही मदद कर सकूँ।",
        "hinglish": "Please thoda aur clear bata dijiye taaki main sahi help kar sakun.",
    },
    "invalid_menu": {
        "en": "Invalid option '{choice}'. Please press 1 to Confirm, 2 to Cancel, or 3 to Reschedule.",
        "hi": "गलत विकल्प '{choice}'। कृपया पुष्टि के लिए 1, रद्द करने के लिए 2, या समय बदलने के लिए 3 दबाएं।",
        "hinglish": "Invalid option '{choice}'. Confirm ke liye 1, Cancel ke liye 2, ya Reschedule ke liye 3 press karein.",
    },
    "no_answer_preserved": {
        "en": "No answer received. Your existing appointment status remains unchanged ({status}).",
        "hi": "कोई उत्तर नहीं मिला। आपकी अपॉइंटमेंट स्थिति वही रहेगी ({status})।",
        "hinglish": "Koi answer nahi mila. Aapki appointment status unchanged hai ({status}).",
    },
    "do_not_call_confirmed": {
        "en": "Understood. We have noted your do-not-call request and will not place automated calls in the future.",
        "hi": "समझ गए। हमने आपका कॉल न करने का अनुरोध दर्ज कर लिया है। भविष्य में हम ऑटोमेटेड कॉल नहीं करेंगे।",
        "hinglish": "Samajh gaye. Humne aapki do-not-call request note kar li hai; future mein automated calls nahi aayengi.",
    },
    "do_not_call_blocked": {
        "en": "Automated call blocked due to customer do-not-call preference.",
        "hi": "ग्राहक की कॉल न करने की प्राथमिकता के कारण ऑटोमेटेड कॉल रोकी गई।",
        "hinglish": "Customer do-not-call flag ki wajah se automated call block ki gayi.",
    },
    "urgent_safety_escalation": {
        "en": (
            "URGENT SAFETY NOTICE: Please switch off the appliance and turn off the main "
            "power/MCB or gas supply immediately if safe. I am escalating this to a human "
            "specialist right now — ordinary scheduling has been stopped."
        ),
        "hi": (
            "तत्काल सुरक्षा सूचना: कृपया सुरक्षित होने पर उपकरण और मुख्य पावर/MCB या गैस सप्लाई "
            "तुरंत बंद करें। मैं इसे अभी मानव विशेषज्ञ को भेज रहा हूँ — सामान्य शेड्यूलिंग रोक दी गई है।"
        ),
        "hinglish": (
            "URGENT SAFETY NOTICE: Please safe hone par appliance aur main power/MCB ya gas supply "
            "turant band kar dijiye. Main ise abhi human specialist ko escalate kar raha hoon — "
            "normal scheduling rok di gayi hai."
        ),
    },
    "faq_escalated": {
        "en": (
            "I don't have verified information to answer that question accurately. "
            "I am escalating it to a human specialist so we don't give you incorrect details."
        ),
        "hi": (
            "इस सवाल का सटीक और सत्यापित उत्तर मेरे पास नहीं है। गलत जानकारी देने से बचने के लिए "
            "मैं इसे मानव विशेषज्ञ को भेज रहा हूँ।"
        ),
        "hinglish": (
            "Is question ka verified exact answer mere paas nahi hai. Galat info dene ke bajaye "
            "main ise human specialist ko escalate kar raha hoon."
        ),
    },
    "repair_cost_unknown": {
        "en": (
            "The exact total repair cost cannot be confirmed until a technician inspects the "
            "appliance. Only the standard inspection/visiting charge is known upfront; "
            "I am escalating your question to a human agent rather than guessing a repair quote."
        ),
        "hi": (
            "तकनीशियन द्वारा जांच किए बिना कुल मरम्मत खर्च की सटीक जानकारी नहीं दी जा सकती। "
            "केवल सामान्य इंस्पेक्शन/विज़िट चार्ज पहले से ज्ञात है; अनुमान लगाने के बजाय मैं इसे "
            "मानव विशेषज्ञ को भेज रहा हूँ।"
        ),
        "hinglish": (
            "Exact total repair cost technician inspection se pehle confirm nahi ki ja sakti. "
            "Sirf standard inspection/visiting charge pehle se pata hai; guess karne ke bajaye "
            "main ise human specialist ko escalate kar raha hoon."
        ),
    },
    "slot_full_handoff": {
        "en": (
            "Your requested slot ({slot}) appears to be full. Scheduling resolution is handled "
            "in Phase 3; I am flagging this for human/scheduling review."
        ),
        "hi": (
            "आपका चुना गया स्लॉट ({slot}) भरा हुआ है। मैं इसे आगे की शेड्यूलिंग और मानव समीक्षा "
            "के लिए भेज रहा हूँ।"
        ),
        "hinglish": (
            "Aapka requested slot ({slot}) full lag raha hai. Ise scheduling aur human review "
            "ke liye flag kar raha hoon."
        ),
    },
}


def normalize_language(language: str | None) -> str:
    """Map language tag to one of `en`, `hi`, or `hinglish` (fallback `en`)."""
    if not language:
        return "en"
    lowered = language.strip().lower()
    if lowered in {"hi", "hindi"}:
        return "hi"
    if lowered in {"hinglish", "romanized_hindi", "hi-en", "mixed"}:
        return "hinglish"
    return "en"


def get_response_message(key: str, language: str | None = "en", **kwargs: str) -> str:
    """Render a deterministic localized agent response template."""
    lang = normalize_language(language)
    variants = TEMPLATES[key]
    template = variants.get(lang) or variants["en"]
    return template.format(**kwargs) if kwargs else template
