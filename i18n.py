"""UI strings, so a Hindi interface can be added without touching markup.

Templates call `t('nav.library')` rather than hardcoding "Library". Adding a
locale means adding a dict here; no template changes, no build step, no
gettext toolchain (which would need .po compilation and therefore a build
step, which the project constraints rule out).

Missing keys fall back to English rather than raising, so a partial
translation degrades to mixed language instead of a 500. `LOCALES` lists what
is offered in the UI.

Hindi was held back from `LOCALES` for a long time because the column was
only 21 of 55 keys - switching to it produced a half-English page, which is
worse than not offering it. It is complete now, so it is offered.
"""

STRINGS = {
    "en": {
        # nav / chrome
        "brand.tagline": "Know what to read next",
        "nav.library": "Library",
        "nav.theme": "Switch light or dark",
        "nav.language": "Language",
        "nav.stats": "Stats",
        "nav.free": "Free to read",
        "nav.signin": "Sign in",
        "nav.signup": "Get started",
        "nav.signout": "Sign out",
        "nav.curate": "Curated catalogue",
        "search.placeholder": "Search a title, author or subject…",
        "search.label": "Search books",
        "search.suggestions": "Search suggestions",

        # facets
        "facet.language": "Language",
        "facet.language.all": "All languages",
        "facet.language.en": "English",
        "facet.language.hi": "हिन्दी (Hindi)",
        "facet.access": "Availability",
        "facet.access.all": "Anything",
        "facet.access.free": "Free to read",
        "facet.apply": "Apply",

        # access levels
        "access.read_free": "Free to read",
        "access.borrow": "Borrowable",
        "access.preview": "Preview only",
        "access.metadata_only": "Details only",

        # shelves
        "shelf.want": "Want to read",
        "shelf.reading": "Reading now",
        "shelf.finished": "Finished",
        "shelf.add": "Add to shelf",
        "shelf.remove": "Remove",

        # reader
        "read.open": "Read now",
        "read.continue": "Continue reading",
        "read.page": "Page",
        "read.of": "of",
        "read.prev": "Previous",
        "read.next": "Next",
        "read.external": "Open on source site",
        "read.download": "Download",
        "read.progress_saved": "Progress saved",
        "read.source": "Text supplied by",

        # onboarding
        "onboard.title": "Tell us who you are",
        "onboard.sub": "Two questions. It makes your first recommendations useful.",
        "onboard.role": "I am a…",
        "onboard.role.student": "School student",
        "onboard.role.college": "College student",
        "onboard.role.teacher": "Teacher",
        "onboard.role.aspirant": "Exam aspirant",
        "onboard.role.reader": "Reading for pleasure",
        "onboard.grade": "Class or year",
        "onboard.stream": "Stream",
        "onboard.exams": "Exams you are preparing for",
        "onboard.language": "Preferred reading language",
        "onboard.skip": "Skip for now",
        "onboard.save": "Save and continue",

        # misc
        "empty.title": "Nothing found",
        "common.by": "by",
        "common.sources": "Sources",
    },

    # Hindi. Partial by design - the point is that the mechanism works and the
    # remaining keys fall back to English rather than breaking the page.
    "hi": {
        "brand.tagline": "आगे क्या "
                         "पढ़ें, जानिये",
        "nav.library": "मेरी लाइब्रेरी",
        "nav.theme": "उजाला या अँधेरा बदलें",
        "nav.language": "भाषा",
        "nav.stats": "आँकड़े",
        "nav.free": "मुफ्त पढ़ें",
        "nav.signin": "साइन इन",
        "nav.signup": "शुरू करें",
        "nav.signout": "साइन आउट",
        "search.placeholder": "शीर्षक, लेखक "
                              "या विषय खोजें…",
        "facet.language": "भाषा",
        "facet.language.all": "सभी भाषाओं",
        "facet.access.free": "मुफ्त पढ़ें",
        "access.read_free": "मुफ्त पढ़ें",
        "access.preview": "केवल झलक",
        "shelf.want": "पढ़ना है",
        "shelf.reading": "पढ़ रहे हैं",
        "shelf.finished": "पूर्ण",
        "shelf.add": "शेल्फ में जोड़ें",
        "read.open": "अभी पढ़ें",
        "read.next": "अगला",
        "read.prev": "पिछला",
        "common.by": "द्वारा",
    
        # Completed so the Hindi UI is whole rather than half-English.
        # Until now `LOCALES` shipped English only for exactly that reason:
        # 21 of 55 keys were translated, so switching to Hindi produced a
        # mixed-language page. All 55 are present now, so the switcher is on.
        "access.borrow": "उधार लेकर पढ़ें",
        "access.metadata_only": "सिर्फ़ जानकारी",
        "common.sources": "स्रोत",
        "empty.title": "कुछ नहीं मिला",
        "facet.access": "उपलब्धता",
        "facet.access.all": "कोई भी",
        "facet.apply": "लागू करें",
        "facet.language.en": "English (अंग्रेज़ी)",
        "facet.language.hi": "हिन्दी",
        "nav.curate": "चुनी हुई सूची",
        "onboard.exams": "आप किन परीक्षाओं की तैयारी कर रहे हैं",
        "onboard.grade": "कक्षा या वर्ष",
        "onboard.language": "पढ़ने के लिए पसंदीदा भाषा",
        "onboard.role": "मैं हूँ…",
        "onboard.role.aspirant": "प्रतियोगी परीक्षा की तैयारी कर रहा/रही हूँ",
        "onboard.role.college": "कॉलेज का विद्यार्थी",
        "onboard.role.reader": "शौक़ से पढ़ने वाला/वाली",
        "onboard.role.student": "स्कूल का विद्यार्थी",
        "onboard.role.teacher": "शिक्षक",
        "onboard.save": "सहेजें और आगे बढ़ें",
        "onboard.skip": "अभी छोड़ें",
        "onboard.stream": "संकाय",
        "onboard.sub": "दो सवाल। इनसे आपकी पहली सिफ़ारिशें काम की बनेंगी।",
        "onboard.title": "हमें अपने बारे में बताइए",
        "read.continue": "पढ़ना जारी रखें",
        "read.download": "डाउनलोड करें",
        "read.external": "स्रोत की साइट पर खोलें",
        "read.of": "में से",
        "read.page": "पृष्ठ",
        "read.progress_saved": "प्रगति सहेजी गई",
        "read.source": "पाठ का स्रोत",
        "search.label": "किताबें खोजें",
        "search.suggestions": "खोज सुझाव",
        "shelf.remove": "हटाएँ",
    },
}

# Only locales listed here appear in the UI switcher. "hi" stays out until its
# column is complete - offering a half-translated interface is worse than one
# language done properly.
LOCALES = [("en", "English"), ("hi", "हिन्दी")]

DEFAULT_LOCALE = "en"


def translate(key, locale=DEFAULT_LOCALE):
    """Look up a string, falling back to English then to the key itself."""
    table = STRINGS.get(locale) or {}
    if key in table:
        return table[key]
    fallback = STRINGS.get(DEFAULT_LOCALE, {})
    return fallback.get(key, key)


def make_translator(locale):
    """Bound translator for the request, injected into templates as `t`."""
    def t(key):
        return translate(key, locale)
    return t


def coverage(locale):
    """Fraction of English keys a locale actually provides. Used by tests to
    stop a locale being switched on while it is still mostly English."""
    base = STRINGS.get(DEFAULT_LOCALE, {})
    table = STRINGS.get(locale, {})
    if not base:
        return 0.0
    return round(len([k for k in base if k in table]) / len(base), 3)
