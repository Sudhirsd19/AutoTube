"""Trending Topic Finder & Anti-Repetition Deduplication Engine."""

import difflib
import json
import random
import re
import time
import unicodedata
from pathlib import Path
from typing import List, Optional, Set, Tuple

from autotube.config import PROJECT_ROOT, get_config
from autotube.scripting.generator import CANDIDATE_MODELS
from autotube.utils.console import print_info, print_success, print_warning
from google import genai
from google.genai import types

HISTORY_FILE = PROJECT_ROOT / "config" / "published_history.json"

# Niche keywords to canonical category mapping
NICHE_KEYWORD_MAPPINGS = {
    "mind glitch": "psychology",
    "subconscious": "psychology",
    "dark psychology": "psychology",
    "body language": "psychology",
    "psychology": "psychology",
    "quantum": "science",
    "science": "science",
    "physics": "science",
    "biology": "science",
    "bharat": "bharat_vigyan",
    "vigyan": "bharat_vigyan",
    "prachin": "bharat_vigyan",
    "प्राचीन": "bharat_vigyan",
    "मंदिर": "bharat_vigyan",
    "simulation": "glitch_matrix",
    "matrix": "glitch_matrix",
    "ocean": "ocean",
    "deep earth": "ocean",
    "sea": "ocean",
    "trench": "ocean",
    "itihas": "history",
    "history": "history",
    "khopiya": "history",
    "cosmic": "space",
    "space": "space",
    "universe": "space",
    "astronomy": "space",
    "ai & future": "ai_future",
    "ai": "ai_future",
    "artificial intelligence": "ai_future",
    "declassified": "conspiracy",
    "conspiracies": "conspiracy",
    "secret": "conspiracy",
    "mythology": "mythology",
    "cartoon": "cartoon",
    "animation": "cartoon",
    "mystery": "mystery",
    "animal": "animal_secrets",
    "creature": "animal_secrets",
    "bird": "animal_secrets",
    "wildlife": "animal_secrets",
    "beast": "animal_secrets",
    "जानवर": "animal_secrets",
    "जीव": "animal_secrets",
    "ancient engineering": "ancient_engineering",
    "ancient tech": "ancient_engineering",
    "megalith": "ancient_engineering",
    "pyramid": "ancient_engineering",
    "gobekli": "ancient_engineering",
    "kailasa": "ancient_engineering",
    "quantum matrix": "quantum_matrix",
    "quantum paradox": "quantum_matrix",
    "simulation bug": "quantum_matrix",
    "simulation glitch": "quantum_matrix",
    "time dilation": "quantum_matrix",
    "daily mirror": "daily_mirror",
    "daily_mirror": "daily_mirror",
    "daily theme": "daily_mirror",
    "daily_theme": "daily_mirror",
    "dark mindset": "dark_mindset",
    "dark_mindset": "dark_mindset",
    "monologue": "dark_mindset",
    "stoic": "dark_mindset",
    "self respect": "dark_mindset",
    "joker": "dark_mindset",
    "dark_psychology": "dark_psychology",
}

GITA_MOTIVATION_FALLBACK_FOCUS = (
    "Bhagavad Gita and ancient Indian scripture life lessons, karma yoga, self-discipline, "
    "resilience, non-attachment, inner peace, ethical choices and practical motivation. "
    "Never invent quotations, chapter numbers or scientific claims attributed to scripture."
)


VIRAL_NICHES = {
    "space": "Mind-bending cosmic mysteries, black holes, rogue planets, cosmic radiation, universe boundaries, quantum vacuum decay",
    "science": "Shocking physics paradoxes, quantum mechanics anomalies, strange biology glitches, crazy discoveries, time perception",
    "history": "Bizarre historical events, untold ancient secrets, ruthless rulers, hidden lost libraries, catastrophic ancient events",
    "psychology": "Dark psychology, human mind tricks, subconscious cognitive biases, body language micro-expressions, manipulation defense",
    "mystery": "Unsolved global enigmas, deep earth anomalies, forbidden archaeological discoveries, eerie legends, impossible ancient maps",
    "mythology": "Ancient Indian mythological secrets, sacred divine weapons, unsolved epic mysteries, lost temples, celestial beings",
    "gita_motivation": GITA_MOTIVATION_FALLBACK_FOCUS,
    "bharat_vigyan": "Bharat Ka Adbhut Vigyan: Kailasa Temple Ellora impossible monolithic carving from top down, Padmanabhaswamy Vault B acoustic snake lock, Delhi Iron Pillar 1600-year rustproof mystery, Ram Setu floating stone acoustics, Lepakshi hanging pillar gravity anomaly, Brihadeeswarar Temple 80-ton granite dome science",
    "glitch_matrix": "Glitch in the Matrix & Time Slips: The Man from Taured 1954 mystery, Pan American Flight 914 37-year time jump, Green Children of Woolpit, simulation hypothesis physical proofs, parallel universe sightings, quantum timeline shifts, deja vu glitches",
    "ocean": "Deep sea abyssal horrors, Mariana Trench sonar anomalies, Point Nemo alien sounds, giant colossal squids, glowing ocean milky seas, deep underwater brine pools",
    "ai_future": "Artificial general intelligence consciousness, dead internet theory, brain-computer neural lace risks, quantum cryptography collapse, synthetic biology paradoxes",
    "conspiracy": "Declassified FBI & CIA files, Project Stargate remote viewing, Guy Hottel UFO memos, Area 51 secret reverse engineering, Svalbard seed vault mysteries",
    "cartoon": "Funny 3D Pixar animated animal adventures, quirky pets with secret superhero lives, hilarious baby dinosaur mishaps, funny mischievous robot fails, adorable comedy cartoon stories",
    "animal_secrets": "Mind-blowing animal secrets, insane biological superpowers, animal speed & flight comparisons (Peregrine falcon 390 km/h dive vs cheetah, bite forces of apex predators), immortal jellyfish, pistol shrimp thermal shockwave, honey badger venom immunity, bizarre deep sea creatures, electric eel shock voltage",
    "ancient_engineering": "Impossible Ancient Engineering & Megaliths: Kailasa Temple Ellora monolithic rock carving from top down, Great Pyramids Giza acoustic & thermal anomalies, Göbekli Tepe 12,000-year megaliths, Antikythera Mechanism 2,000-year analog computer, Puma Punku precision stones, submerged Dwarka megaliths, Machu Picchu earthquake-proof masonry",
    "quantum_matrix": "Quantum Paradoxes & Simulation Reality: The Quantum Zeno effect freezing atoms under observation, Time dilation traps where your head ages faster than your feet, Boltzmann brain paradox, vacuum decay cosmic bubble, double slit experiment observer effect, simulation hypothesis physical proofs",
    "dark_mindset": "Dark Mindset, Stoic Character, Silent Power, Outgrowing People & Self-Respect Monologues (Joker / Noir Cinema vibe)",
    "dark_psychology": "Dark Psychology Tactics, Reading Micro-Signals, Boundaries, Frame Control & Social Respect Rules",
}

# 2-Lane Dark Mindset 7-Day Non-Repeating Calendar for @cosmochro
DAY_WISE_DARK_MINDSET_EN = {
    0: {"niche": "dark_mindset", "name": "Silent Discipline & Hard Work", "description": "Dark Mindset monologue about building in total silence, ignoring applause, and outworking doubt"},
    1: {"niche": "dark_mindset", "name": "Outgrowing Fake Loyalty", "description": "Dark Mindset monologue about why people resent growth and walking away from fake friends"},
    2: {"niche": "dark_mindset", "name": "Pain Turns Into Cold Focus", "description": "Dark Mindset monologue about converting betrayal and hardship into unshakeable emotional calm"},
    3: {"niche": "dark_mindset", "name": "Never Explain Yourself", "description": "Stoic Dark Mindset monologue about silence being the loudest response to disrespect"},
    4: {"niche": "dark_mindset", "name": "Loneliness Is A Filter", "description": "Dark Mindset monologue about why high standards isolate you from shallow crowds"},
    5: {"niche": "dark_mindset", "name": "Stoic Strength Under Pressure", "description": "Joker/Noir monologue about mastering anger, composure, and staying calm in chaos"},
    6: {"niche": "dark_mindset", "name": "Reset & Zero Excuses", "description": "Dark Mindset monologue about dropping validation, cutting dead weight, and owning your fate"},
}

DAY_WISE_DARK_PSYCHOLOGY_EN = {
    0: {"niche": "dark_psychology", "name": "The 3-Second Power Pause", "description": "Dark Psychology rule on pausing 3 seconds before replying to seize control of any conversation"},
    1: {"niche": "dark_psychology", "name": "Spotting Fake Respect", "description": "Dark Psychology breakdown of micro-signals that expose hidden envy and fake politeness"},
    2: {"niche": "dark_psychology", "name": "Mirroring & Frame Control", "description": "Dark Psychology tactic for winning tense arguments calmly without raising your voice"},
    3: {"niche": "dark_psychology", "name": "The Scarcity Effect", "description": "Dark Psychology explanation of why constant availability destroys respect and leverage"},
    4: {"niche": "dark_psychology", "name": "Reverse Psychology In Conflict", "description": "Dark Psychology defense against provocation by refusing to give an emotional reaction"},
    5: {"niche": "dark_psychology", "name": "Vocal & Eye Dominance", "description": "Dark Psychology guide to commanding presence with calm eye contact and slower speech"},
    6: {"niche": "dark_psychology", "name": "Guilt-Tripping Defense", "description": "Dark Psychology rule on shutting down emotional manipulation with one calm sentence"},
}

# 7-Day Content Schedule Tailored specifically for English (USA / Global Audience)
DAY_WISE_NICHES_EN = {
    0: {  # Monday
        "niche": "space",
        "name": "Cosmic Extremes & Deep Space Horrors",
        "bgm": "space",
        "description": "Mind-bending cosmic mysteries for US audience: Supermassive black hole event horizons, rogue planet collision orbits, quantum vacuum decay, Fermi paradox scary solutions, James Webb space telescope anomalies, strange signals from deep space",
    },
    1: {  # Tuesday
        "niche": "glitch_matrix",
        "name": "Simulation Glitches & Parallel Universes",
        "bgm": "space",
        "description": "Glitch in the matrix & simulation theory for US audience: The 1954 Man from Taured, Pan American Flight 914 37-year time jump, real physical evidence we live in a computed simulation, quantum timeline shifts, shared mass false memories (Mandela effect), time slip testimonies",
    },
    2: {  # Wednesday
        "niche": "psychology",
        "name": "Dark Psychology & FBI Profiling Secrets",
        "bgm": "auto",
        "description": "Dark psychology, behavioral profiling & FBI interrogation tactics for US audience: Subconscious cognitive bias exploitation, micro-expression deception spotting, emotional manipulation defense, linguistic markers of lying, Machiavellian psychological tricks",
    },
    3: {  # Thursday
        "niche": "ocean",
        "name": "Deep Ocean Horrors & Abyssal Anomalies",
        "bgm": "space",
        "description": "Deep sea abyssal terrors & oceanic anomalies for US audience: Mariana Trench extreme depth sound anomalies, Point Nemo oceanic pole of inaccessibility, giant colossal squids, deep toxic underwater brine lakes, underwater sonar anomalies like The Bloop and Julia",
    },
    4: {  # Friday
        "niche": "quantum_matrix",
        "name": "Quantum Paradoxes & Simulation Reality",
        "bgm": "space",
        "description": "Quantum paradoxes & simulation physics for US audience: The Quantum Zeno effect freezing reality under observation, Boltzmann brain paradox, vacuum decay cosmic bubble, quantum entanglement spooky action, time dilation traps, AI emergent consciousness",
    },
    5: {  # Saturday - Tailored for USA Audience (Declassified Secrets & Government Conspiracies)
        "niche": "conspiracy",
        "name": "Declassified FBI & CIA Secrets / US Government Conspiracies",
        "bgm": "history",
        "description": "Declassified US government, FBI & CIA secret files: Project Stargate remote viewing psychic experiments, Area 51 secret reverse-engineering files, Operation Starfish Prime nuclear space detonation, Project MKUltra cognitive experiments, Svalbard global seed vault, 1947 Roswell declassified memos, hidden DARPA projects",
    },
    6: {  # Sunday - High Engagement American Mysteries
        "niche": "mystery",
        "name": "Unsolved American Enigmas & Bizarre Disappearances",
        "bgm": "history",
        "description": "Unsolved enigmas and eerie anomalies for US audience: Skinwalker Ranch electromagnetic and animal mutilation anomalies, the vanished Roanoke colony, bizarre national park vanishings (Missing 411 phenomena), Dyatlov Pass anomaly, Voynich manuscript cryptanalysis failure",
    },
}

# 7-Day Content Schedule Tailored specifically for Hindi Audience (@bgyanmantra)
DAY_WISE_NICHES_HI = {
    0: {  # Monday
        "niche": "space",
        "name": "अंतरिक्ष व ब्रह्मांड के रहस्य (Cosmic Space & Universe Mysteries)",
        "bgm": "space",
        "description": "Mind-bending cosmic mysteries in Hindi: Black holes, neutron stars, time dilation in space, rogue wandering planets, cosmic radiation anomalies, boundaries of universe, James Webb telescope shock discoveries",
    },
    1: {  # Tuesday
        "niche": "ancient_engineering",
        "name": "प्राचीन भारत व विश्व के अजूबे (Impossible Ancient Megaliths & Architecture)",
        "bgm": "history",
        "description": "Impossible Ancient Engineering & Megaliths in Hindi: Kailasa Temple Ellora monolithic carving from single rock top-down, Giza Great Pyramids acoustic anomalies, Submerged Dwarka city, Tanjore Brihadeeswarar 80-ton granite dome, Lepakshi hanging pillar, Puma Punku precision stones",
    },
    2: {  # Wednesday
        "niche": "psychology",
        "name": "माइंड हैक्स व डार्क साइकोलॉजी (Dark Psychology & Brain Glitches)",
        "bgm": "auto",
        "description": "Dark psychology and human mind glitches in Hindi: Subconscious cognitive tricks, body language micro-expressions, manipulation defense, Mandela effect, eye movement lies detection, memory bugs",
    },
    3: {  # Thursday
        "niche": "ocean",
        "name": "गहरा समंदर व पाताल लोक (Deep Ocean Terrors & Earth Secrets)",
        "bgm": "space",
        "description": "Deep ocean abyss and earth secrets in Hindi: Mariana Trench sound anomalies, Point Nemo spacecraft graveyard, giant squid abyssal horrors, underwater toxic brine pools, mysterious subterranean caves",
    },
    4: {  # Friday
        "niche": "quantum_matrix",
        "name": "क्वांटम दुनिया व सिमुलेशन बग्स (Quantum Paradoxes & Simulation Reality)",
        "bgm": "space",
        "description": "Quantum paradoxes and simulation reality in Hindi: Time dilation traps where time moves differently, Quantum Zeno effect freezing particles, double-slit observer effect, simulation hypothesis real glitch proofs",
    },
    5: {  # Saturday - Tailored for Hindi Audience (Wild Animals Secrets & Superpowers)
        "niche": "animal_secrets",
        "name": "जानवरों के गुप्त रहस्य व सुपरपावर (Wild Animals Secrets & Biological Superpowers)",
        "bgm": "auto",
        "description": "Mind-blowing animal secrets and crazy biological superpowers in Hindi: Immortal jellyfish reversing aging, pistol shrimp punch creating sun surface heat shockwave, peregrine falcon 390 km/h dive speed vs cheetah, honey badger venom immunity, tardigrades surviving vacuum of space, electric eel 860-volt shock, deep sea glowing vampire squid, predator bite force comparisons",
    },
    6: {  # Sunday
        "niche": "mystery",
        "name": "दुनिया के अनसुलझे रहस्य (Unsolved World Enigmas & Strange Phenomena)",
        "bgm": "history",
        "description": "Shocking global unsolved mysteries in Hindi: Bermuda Triangle electromagnetic anomalies, mysterious Taos Hum sound, 1518 dancing plague, Green Children of Woolpit, Ball Lightning physics, Hessdalen atmospheric lights, Tanganyika laughter epidemic, Ghost ship Mary Celeste",
    },
}

# Evening Hindi Slot (slot_4) shifts the weekly rotation so Lunch (slot_2) and Prime Time (slot_4)
# NEVER duplicate the same niche or repeat historical topics on the same day.
DAY_WISE_NICHES_HI_SLOT4 = {
    0: DAY_WISE_NICHES_HI[2],  # Mon Evening -> Dark Psychology (while Mon Lunch -> Space)
    1: {
        "niche": "ai_future",
        "name": "AI, रोबोटिक्स व भविष्य का विज्ञान (AI & Future Science Anomalies)",
        "bgm": "space",
        "description": "Shocking AI, neural tech, robotics & future science in Hindi: Dead Internet Theory, AI creating secret languages, Quantum computing cryptography, Neuralink brain-computer interfaces, DNA data storage, neuromorphic chips",
    },  # Tue Evening -> AI & Future (while Tue Lunch -> Ancient Engineering, limiting monuments to 1 slot/week)
    2: DAY_WISE_NICHES_HI[5],  # Wed Evening -> Animal Superpowers (while Wed Lunch -> Dark Psychology)
    3: {
        "niche": "science",
        "name": "अद्भुत विज्ञान व भौतिकी के चमत्कार (Shocking Physics & Natural Science)",
        "bgm": "auto",
        "description": "Mind-bending physics, biology & earth science in Hindi: Mpemba hot water freezing paradox, Sonoluminescence star-in-a-jar, Superfluid helium climbing walls, Prince Rupert drop unbreakable glass, Earth's inner core rotation",
    },  # Thu Evening -> Science & Physics (while Thu Lunch -> Deep Ocean)
    4: {
        "niche": "conspiracy",
        "name": "डीक्लासिफाइड फाइलें व गुप्त रहस्य (Declassified Files & Global Enigmas)",
        "bgm": "history",
        "description": "Declassified CIA/FBI documents & scientific enigmas in Hindi: Project Stargate remote viewing, Svalbard Global Seed Vault, Wow Signal 1977, Project Azorian deep-sea recovery, Area 51 & MKUltra declassified archives",
    },  # Fri Evening -> Declassified Files (while Fri Lunch -> Quantum Paradoxes)
    5: DAY_WISE_NICHES_HI[0],  # Sat Evening -> Deep Space (while Sat Lunch -> Animal Superpowers)
    6: {
        "niche": "glitch_matrix",
        "name": "टाइम स्लिप व सिमुलेशन बग्स (Glitch in the Matrix & Time Slips)",
        "bgm": "space",
        "description": "Time slips, cognitive glitches & simulation anomalies in Hindi: The Man from Taured 1954, Pan Am Flight 914 mystery, Mandela Effect mass false memories, Deja Vu neuroscience glitches, Semantic satiation phenomenon",
    },  # Sun Evening -> Matrix & Time Slips (while Sun Lunch -> Global Mystery)
}

DAY_WISE_NICHES = DAY_WISE_NICHES_EN

DAILY_ROTATION_TRIGGERS = (
    "daily_mirror", "daily_theme", "day_wise", "day-wise", "daily_schedule",
    "auto_day", "daily", "daily rotating", "rotating", "rotation", "rotate",
    "dynamic", "theme of the day", "har din alag", "alag topic", "daily rotate",
)


def is_day_wise_niche(raw_niche: Optional[str]) -> bool:
    """Return True when a slot's niche requests automatic day-wise theme rotation."""
    raw_lower = str(raw_niche or "").lower().strip()
    if not raw_lower:
        return True
    return any(trig in raw_lower for trig in DAILY_ROTATION_TRIGGERS)


def get_ist_now():
    """Return current datetime in IST (UTC+05:30) so day-wise rotation matches India schedule across servers."""
    import datetime
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    return datetime.datetime.now(tz_ist)


def get_day_wise_niche(weekday=None, language: str = "en", slot_id: Optional[str] = None) -> dict:
    if weekday is None:
        weekday = get_ist_now().weekday()
    is_hindi = str(language or "").lower().startswith("hi")
    if is_hindi:
        sid = str(slot_id or "").strip().lower()
        if sid == "slot_4":
            return DAY_WISE_NICHES_HI_SLOT4.get(weekday % 7, DAY_WISE_NICHES_HI_SLOT4[0])
        return DAY_WISE_NICHES_HI.get(weekday % 7, DAY_WISE_NICHES_HI[0])
    return DAY_WISE_NICHES_EN.get(weekday % 7, DAY_WISE_NICHES_EN[0])

# Bilingual stop words for accurate semantic normalization
STOPWORDS: Set[str] = {
    # English fillers & auxiliaries
    "the", "a", "an", "in", "of", "and", "for", "is", "was", "that", "this",
    "with", "its", "it", "to", "on", "at", "by", "why", "how", "what", "who",
    "when", "where", "are", "be", "been", "from", "as", "into", "all", "your",
    "you", "our", "we", "they", "them", "their", "just", "more", "about",
    "than", "then", "there", "these", "those", "can", "will", "would", "could",
    # Hindi / Hinglish fillers
    "का", "की", "के", "में", "पर", "से", "और", "है", "था", "थी", "थे", "हैं",
    "को", "ने", "एक", "यह", "वह", "तो", "भी", "ही", "किया", "गया", "रहा", "रहे",
    "रही", "लिए", "तक", "वाले", "वाली", "वाला", "होता", "होती", "होते", "हुए",
    "क्या", "क्यों", "कैसे", "कहाँ", "कब", "कौन", "अपना", "अपनी", "अपने", "अगर",
    "या", "नहीं", "बारे", "पास", "कर", "दिया", "दिए", "हो", "पे"
}

# Canonical cross-language entities to detect same stories told in English vs Hindi
CANONICAL_ENTITIES = [
    # Bharat Vigyan / Temples / Ancient Wonders
    {"kailasa", "ellora", "कैलास", "कैलासा", "कैलाश", "एलोरा"},
    {"padmanabhaswamy", "vault b", "पद्मनाभस्वामी", "वॉल्ट बी", "तिजोरी", "सातवां तहखाना"},
    {"iron pillar", "delhi pillar", "लौह स्तंभ", "लोहे के खंभे", "लोहे का स्तंभ", "कुतुब मीनार स्तंभ"},
    {"ram setu", "adam bridge", "राम सेतु", "नल नील"},
    {"lepakshi", "hanging pillar", "लेपाक्षी", "झूलता खंभा", "झूलता हुआ खंभा"},
    {"brihadeeswarar", "thanjavur", "बृहदेश्वर", "वृहदेश्वर", "तंजावुर", "तंजौर"},
    {"dwarka", "submerged city", "द्वारका", "समुद्र में डूबी द्वारका"},
    {"konark", "sun temple", "कोणार्क", "सूर्य मंदिर"},
    {"vimana", "vymaanika", "विमान", "प्राचीन विमान"},
    {"brahmastra", "ब्रह्मास्त्र"},
    {"mohenjo daro", "harappa", "मोहनजोदड़ो", "हड़प्पा"},
    {"ajanta", "अजंता"},
    {"varahamihira", "वराहमिहिर"},
    {"sushruta", "सुश्रुत"},
    {"wootz", "damascus steel", "वूट्ज", "दमिश्क"},
    {"gobekli tepe", "गोबेक्लि", "गोबेकली"},
    {"derinkuyu", "cappadocia", "डेरिंकुयु", "कप्पाडोसिया"},
    {"yonaguni", "योनागुनी"},
    {"giza", "गीज़ा"},
    {"baghdad battery", "बगदाद बैटरी"},
    {"self-cooling bricks", "self cooling bricks", "सेल्फ-कूलिंग ईंटें"},

    # Space & Cosmic Mysteries
    {"great attractor", "ग्रेट अट्रैक्टर"},
    {"mariana trench", "mariana", "मारियाना ट्रेंच", "मारियाना"},
    {"bermuda triangle", "bermuda", "बरमूडा ट्रायंगल", "बरमूडा"},
    {"voynich", "वॉयनिच", "वोयनिच"},
    {"antarctica", "piri reis", "lake vostok", "अंटार्कटिका", "पिरी रीस", "वोस्तोक"},
    {"sphinx", "स्फिंक्स"},
    {"taured", "man from taured", "टॉरेड", "टौरेड"},
    {"flight 914", "pan american 914", "फ्लाइट 914"},
    {"dancing plague", "डांसिंग प्लेग"},
    {"roswell", "airl", "matilda", "रोसवेल", "एयरल", "मटिल्डा"},
    {"boltzmann brain", "बोल्ट्ज़मैन"},
    {"quantum eraser", "क्वांटम इरेज़र"},
    {"quantum zeno", "ज़ेनो इफ़ेक्ट", "जेनो इफेक्ट"},
    {"vacuum decay", "false vacuum", "वैक्यूम डिके"},
    {"double slit", "डबल स्लिट"},
    {"bootes void", "बोएटेस वॉयड", "अंतरिक्ष का वह भयानक गड्ढा"},
    {"boomerang nebula", "बोमरैंग नेबुला"},
    {"55 cancri", "diamond planet", "55 कैनक्री", "डायमंड प्लैनेट"},
    {"earth lost gravity", "lost gravity for 5", "ग्रेविटी 5 सेकंड", "गुरुत्वाकर्षण 5 सेकंड"},
    {"head ages faster", "age faster than your feet", "सिर की उम्र आपके पैरों से"},
    {"philadelphia experiment", "philadelphia naval experiment", "फिलाडेल्फिया"},
    {"immortal jellyfish", "turritopsis", "अमर जेलीफिश", "अमर जेलीफ़िश"},
    {"alexandria", "lost library", "सिकंदरिया", "अलेक्जेंड्रिया"},
    {"antikythera", "एंटीकाइथेरा", "प्राचीन कंप्यूटर"},
    {"dyatlov", "द्यातलोव"},
    {"dead internet", "डेड इंटरनेट"},
    {"mandela effect", "मंडेला इफ़ेक्ट"},
    {"point nemo", "पॉइंट नीमो"},
    {"brine pool", "खारे पानी की झीलें"},
    {"pistol shrimp", "पिस्तौल झींगा"},
    {"mantis shrimp", "मैंटिस श्रिम्प", "मैंटिस झींगा"},
    {"peregrine falcon", "पेरेग्रीन बाज़"},
    {"honey badger", "हनी बैजर"},
    {"tardigrade", "water bear", "टार्डिग्रेड"},
    {"axolotl", "एक्सोलोटल"},
    {"electric eel", "इलेक्ट्रिक ईल"},
    {"mimic octopus", "मिमिक ऑक्टोपस"},
    {"project stargate", "प्रोजेक्ट स्टारगेट"},
    {"svalbard", "seed vault", "स्वालबार्ड"},
    {"denver airport", "डेनवर एयरपोर्ट"},
    {"mpemba", "मपेम्बा"},
    {"bose-einstein", "bose einstein", "बोसे-आइंस्टीन"},
    {"tunguska", "तुंगुस्का"},
    {"greek fire", "ग्रीक फायर"},
]

# Rich, multi-faceted fallback pools (18 diverse topics per niche)
GITA_MOTIVATION_FALLBACKS = [
    "Bhagavad Gita: How to Work Without Being Controlled by the Result",
    "What the Gita Teaches About Fear of Failure and Starting Again",
    "The Meaning of Nishkama Karma in Everyday Life",
    "How the Gita Explains a Steady Mind During Difficult Times",
    "Krishna's Guidance to Arjuna: Acting Clearly When You Feel Confused",
    "A Gita-Inspired Way to Stop Comparing Your Journey With Others",
    "What Ancient Indian Wisdom Says About Discipline and Patience",
    "How to Turn Setbacks Into Learning Without Losing Your Peace",
    "Gita Life Lesson: Focus on the Next Right Action",
    "The Difference Between Desire, Duty and Attachment in the Gita",
    "How the Idea of Dharma Can Guide Difficult Decisions",
    "What the Upanishads Teach About Knowing Your Inner Self",
    "Chanakya Niti: Why Self-Control Matters More Than Empty Promises",
    "Ancient Wisdom on Speaking Less and Choosing Words Carefully",
    "How Reflection and Daily Practice Build a More Steady Mind",
    "A Scripture-Inspired Lesson on Patience, Courage and Responsibility",
    "What the Gita's Sthitaprajna Ideal Means in Modern Life",
    "A Practical Reflection on Karma, Effort and Emotional Balance",
]


NICHE_FALLBACKS = {
    "gita_motivation": GITA_MOTIVATION_FALLBACKS,
    "space": [
        "Why You Would Age Backwards Near A Supermassive Neutron Star",
        "The Rogue Planet Wandering Towards Our Solar System Unseen",
        "What If Earth Lost Gravity For Exactly 5 Seconds",
        "The Scariest Sound Ever Recorded In Deep Space By Deep Space Probes",
        "The Planet Where It Rains Molten Glass Sideways At 5000 MPH",
        "The Mystery Of The Boomerang Nebula The Absolute Coldest Place In Space",
        "What Would Truly Happen If A Micro Black Hole Entered Our Solar System",
        "The Great Attractor: The Invisible Entity Dragging Entire Galaxies Towards It",
        "The Diamond Planet 40 Light Years Away Valued At 26 Nonillion Dollars",
        "Why Time Actually Stops At The Event Horizon Of A Black Hole",
        "The Cosmic Web: Physical Evidence That Our Universe Is Inside A Giant Brain",
        "The Dark Matter Hurricane Currently Passing Through Earth Unnoticed",
        "What Lies In The Void Of Bootes: The Emptiest Place In The Known Universe",
        "The Methuselah Star That Appears Older Than The Universe Itself",
        "The Fast Radio Burst From Deep Space Repeating Exactly Every 16 Days",
        "What Happens When Two Supermassive Black Holes Collide At Speed Of Light",
        "The Dyson Sphere Mystery: What Alien Megastructure Surrounds Tabby's Star",
        "The Big Rip Paradox: How Phantom Energy Could Tear Space Atoms Apart",
        "The Magnetar Star That Released Energy In 0.1 Seconds Equal To 100,000 Years Of Our Sun",
        "The Cosmic Void Of Canes Venatici: A 1-Billion-Light-Year Hole Where Matter Does Not Exist",
        "The Hellish Exoplanet K2-141b Where Ocean Is Made Of Liquid Rock And It Rains Supersonic Pebbles",
        "The Interstellar Wanderer Oumuamua: The Cigar-Shaped Cosmic Visitor Accelerating Without Gas",
        "The Diamond Core Of White Dwarf BPM 37093 Crystallized Into Billions Of Trillion Carats",
        "The Ghost Galaxy Dragonfly 44: Made Of 99.99 Percent Invisible Dark Matter",
        "The Quadruple Gravitational Lens Splitting A Single Quasar Into 4 Clones In Space",
        "The Zombie Star That Refused To Die And Detonated In 5 Consecutive Supernovae",
        "The Cosmic Microwave Background Cold Spot: A Potential Collision Bruise With Another Universe",
    ],
    "science": [
        "What Actually Happens In Your Brain When You Experience Sudden Deja Vu",
        "The Bizarre Quantum Experiment Proving The Past Can Be Modified",
        "The Biological Glitch In The Immortal Jellyfish That Completely Reverses Aging",
        "Why Boiling Water Freezes Faster Than Cold Water (The Mpemba Paradox)",
        "What Existed In The Universe Exactly One Second Before The Big Bang",
        "The Quantum Zeno Effect: Why A Particle Never Changes If You Keep Watching It",
        "The Double-Slit Experiment Anomaly: How Consciousness Alters Physical Matter",
        "Why All Solid Objects Around You Are Actually 99.999% Empty Space",
        "The Tachyonic Paradox: What Happens If Information Travels Faster Than Light",
        "The Neurological Reason Why Human Beings Cannot Imagine A Brand New Color",
        "How Synthetic DNA Could Store The Entire World's Internet In A Single Teaspoon",
        "The Antimatter Asymmetry: Why Did Matter Win The Big Bang Annihilation War",
        "Absolute Zero Glitch: The Bizarre State Of Matter Known As Bose-Einstein Condensate",
        "The Non-Newtonian Physics Of Oobleck: Liquid That Turns Into Armor Under Stress",
        "Why Gravity Is Trillions Of Times Weaker Than All Other Fundamental Forces",
        "The Time Dilation In Near-Death States: Why Dying Brains Slow Down Seconds Into Hours",
        "The Spooky Action At A Distance: Quantum Entanglement Verified Over 1200 Kilometers",
        "Schrodinger's Living Paradox: Real Quantum Superposition Observed In Lab Atoms",
    ],
    "bharat_vigyan": [
        "Kailasa Temple Ellora: How Ancient Architects Carved 400,000 Tons Of Basalt Top-Down",
        "Padmanabhaswamy Vault B: The Secret Acoustic Lock And Sacred Serpent Mystery",
        "Delhi Iron Pillar: The 1600-Year Rustproof Metallurgy Modern Science Cannot Replicate",
        "Ram Setu Floating Stones: The Geological Porosity And Ancient Acoustic Resonance",
        "Lepakshi Hanging Pillar: The Defiance Of Gravity That British Engineers Failed To Move",
        "Brihadeeswarar Temple: How An 80-Ton Granite Dome Was Hoisted Without Modern Cranes",
        "Dwarka: The 9000-Year-Old Submerged City Discovered Off The Coast Of Gujarat",
        "Konark Sun Temple: The Giant Magnetic Keystones That Steered Ancient Sea Ships",
        "The Musical Pillars Of Vittala Temple Hampi: Seven Musical Swaras Carved In Granite",
        "Sushruta Samhita: How Complex Rhinoplasty Was Performed In India 2600 Years Ago",
        "Vimana Shastra: The Mercury Vortex Propulsion Manuscripts Of Ancient Bharat",
        "The Underground Inverted Architecture Of Rani Ki Vav Built For Water Geometry",
        "Varahamihira: The Ancient Indian Sage Who Located Groundwater Using Termite Mounds",
        "The 1000-Year-Old Lost Wax Casting Of Chola Bronze That Never Rusts",
        "The Lost Saraswati River: Satellite Imagery Proving The 10000-Year Vedic Waterway",
        "The Jantar Mantar Samrat Yantra: Measuring Shadow Time Accurate To 2 Seconds",
        "The Vedic Calculation Of The Speed Of Light Hidden In Ancient Shlokas",
        "The Ajanta Caves Whispering Chambers: Acoustic Amplification Carved In Solid Lava Rock",
        "Puri Jagannath Temple Flag Anomaly: Why The Sacred Dhwaja Always Flutters Against Sea Wind",
        "Somnath Temple Baan Stambh: The Arrow Pillar Marking An Unobstructed Sea Path To Antarctica",
        "Meenakshi Amman Temple: The 33,000 Intricate Sculptures And Ancient Acoustic 1000 Pillar Hall",
        "Chand Baori Abhaneri: The 3500 Geometric Steps Built 1200 Years Ago Staying 5 Degrees Cooler",
        "Mahabalipuram Krishna Butterball: The 250-Ton Boulder Defying Gravity On A 45 Degree Slope",
        "Kedarnath Temple 2013 Flood Anomaly: The Giant Protective Rock Bheem Shila Miraculous Shield",
        "Golconda Fort Acoustic Whisper: A Handclap At The Outer Gate Heard 1 Kilometer Away",
        "Modhera Sun Temple: Designed So The Equinox Sun Directly Illuminates The Sacred Sanctum",
        "Belur Channakeshava Temple: The 12th Century Micro-Carved Lathe-Turned Soapstone Pillars",
    ],
    "glitch_matrix": [
        "The Man From Taured: The 1954 Traveler From A Country That Never Existed",
        "Pan American Flight 914: The Plane That Landed 37 Years After Scheduled Takeoff",
        "The Green Children Of Woolpit: The 12th Century Mystery From A Subterranean Realm",
        "The Simulation Hypothesis: Physicists Uncover Error-Correcting Code In Quantum Reality",
        "The Mandela Effect Patch Note: Proof That Alternate Realities Crossed In 2012",
        "The Object Duplication Glitch: Physical Relics Appearing Simultaneously In Two Places",
        "The 11 Missing Days Of September 1752: Why The Calendar Simply Skipped Forward",
        "The Time Slip At Versailles: Two Oxford Academics Who Walked Into 1789 France",
        "The 1977 Wow Signal: The 72-Second Frequency Burst From A Void Constellation",
        "The Vanishing Village Of Lake Anjikuni: 2000 Inhabitants Erased Overnight In 1930",
        "The Quantum Immortality Paradox: Why Your Consciousness Might Never Experience Death",
        "The Semantic Satiation Glitch: How A Common Word Dissolves Into Gibberish In 30 Seconds",
        "The Phantom Island Of Bermeja: The Landmass Erased From Mexican Sea Charts",
        "The Disappearance Of Flight MH370: The Modern Era's Most Haunting Sky Anomaly",
        "The Holographic Universe Principle: Are We Merely 2D Projections On A Cosmic Boundary",
        "The Anecdotal Time Jumps: Hikers Experiencing 3-Day Hikes In Just 40 Minutes",
        "The Shared Hallucination Mystery: Hundreds Seeing Identical Anomalies Simultaneously",
        "The Double Memory Glitch: Why You Remember Two Completely Different Childhood Homes",
    ],
    "psychology": [
        "The Inception Loop: A Dark Psychology Trick To Plant A Thought In Someone's Mind",
        "3 Subtle Facial Micro-Twitches That Instantly Reveal If Someone Is Deceiving You",
        "The Ben Franklin Effect: How Asking For A Tiny Favor Turns Rivals Into Allies",
        "The Bystander Paralysis: Why Large Crowds Freeze And Refuse To Intervene In Danger",
        "Why Total Silence Is The Most Terrifying Weapon In Any Hostile Negotiation",
        "The Spotlight Illusion: Why Practically Nobody Notices Your Awkward Social Blunders",
        "The Pratfall Effect: Why Small Imperfections Make Charismatic People More Liked",
        "The Door-In-The-Face Technique: How To Ensure Anyone Agrees To Your True Request",
        "The Pygmalion Effect: How Expecting Excellence Rewires Human Potential",
        "Why Toxic Personalities Reflexively Accuse You Of Their Own Secret Flaws",
        "The Cognitive Dissonance Trap: Why People Defend Clearly Broken Beliefs",
        "The Zeigarnik Effect: Why Your Subconscious Brain Refuses To Forget Unfinished Chores",
        "How Involuntary Pupil Dilation Instantly Reveals Emotional Attraction",
        "The Halo Effect: Why People Subconsciously Equate Attractiveness With Morality",
        "The Sunk Cost Fallacy: Why Humans Cling To Sinking Ships And Poisonous Situations",
        "The Chameleon Effect: Why Subconsciously Mirroring Posture Instantly Builds Trust",
        "The Anchoring Bias: How Supermarkets Trick Your Brain Into Spending Three Times More",
        "The Dunning-Kruger Trap: Why Incompetent People Are Absolutely Convinced They Are Right",
    ],
    "mystery": [
        "The 500-Year-Old Piri Reis Map Depicting Antarctica Free Of Ice Caps",
        "Deep Sea Sonar Just Detected A Colossal Artificial Megastructure In Mariana Trench",
        "The Voynich Manuscript: The 15th Century Herbal Codices No Cryptographer Can Crack",
        "The Lost Underground Labyrinth Of Hawara: 3000 Underground Chambers Beneath Egypt",
        "The Eye Of The Sahara (Richat Structure): The Physical Coordinates Of Lost Atlantis",
        "The Baltic Sea Disc Anomaly: The Object That Neutralizes Sonar And Radio Signals",
        "The Giant Siberian Sinkholes Erupting Overnight Across The Arctic Permafrost",
        "The Yonaguni Megaliths: Underwater Steps And Terraces In Japan Defying Geology",
        "The 1000-Year-Old Longyou Caves: Hand-Carved Subterranean Chambers Under China",
        "The Mount Kailash Pyramid Mystery: Why Mountain Climbers Age Rapidly Near Its Base",
        "The Georgia Guidestones Monolith: The Mysterious Sender And The 1980 Warning",
        "The Oak Island Money Pit: The Self-Flooding Booby Trap Guarding Ancient Treasure",
        "The Taos Low-Frequency Hum: The Drone Tormenting An Entire New Mexico Valley",
        "The Antikythera Mechanism: The 2100-Year-Old Greek Clockwork Analog Computer",
        "The Lost Legion Of Crassus: Thousands Of Roman Soldiers Who Disappeared In Ancient China",
        "Gobekli Tepe Megaliths: 12000-Year-Old Carved Temples Built Before Agriculture",
        "The Devil's Kettle Falls: The River In Minnesota That Disappears Into An Infinite Abyss",
        "The Marfa Ghost Lights: Glowing Unexplained Plasma Orbs Floating Above The Desert",
    ],
    "history": [
        "The Roman Emperor Caligula Who Declared War On Neptune And Ordered Soldiers To Stab Waves",
        "The 1518 Dancing Plague Of Strasbourg: Hundreds Danced Uncontrollably Until Collapse",
        "The Lost Colony Of Roanoke: 115 Settlers Who Vanished Leaving A Single Cryptic Word",
        "The Bronze Age Collapse 1177 BC: How The Entire Civilized World Burned Down In 50 Years",
        "The Real Vlad The Impaler: The Psychological Night Attack That Horrified An Empire",
        "The Year Without A Summer 1816: How An Indonesian Volcano Froze The Entire Globe",
        "The 2400-Year-Old Greek Fire Weapon: The Burning Chemical Sea Weapon Water Could Not Extinguish",
        "The Secret Underground Library Of Ivan The Terrible Hidden Beneath The Moscow Kremlin",
        "The Ghost Army Of WWII: The Inflatable Phantom Tanks That Fooled Axis High Command",
        "The Boston Molasses Tidal Wave Of 1919: A 25-Foot Boiling Sticky Wave Engulfing Streets",
        "The 1859 Carrington Solar Superstorm: When Telegraph Lines Burst Into Flames Worldwide",
        "The Disappearance Of The Roman Ninth Legion In The Dense Mists Of Ancient Scotland",
        "The Tunguska Siberian Explosion Of 1908: The Mysterious Airburst That Leveled 80 Million Trees",
        "The Cataclysms Of Herculaneum: Citizens Preserved In Boiling Volcanic Mud For 2000 Years",
        "The Byzantine Sacred Icon That Secretly Saved Constantinople From A Sea Siege",
        "The Dancing War Planes Of The 1942 Battle Of Los Angeles Air Raid Over Midnight Skies",
        "The Strange Assassination Of Grigori Rasputin: The Siberian Mystic Who Survived Cyanide",
        "The 1932 Australian Great Emu War: When Royal Artillery Failed Against Flightless Birds",
    ],
    "ocean": [
        "Deep Sea Hydrophones Just Detected A Terrifying Ultra-Low Resonance (The Bloop)",
        "Point Nemo: The Deep Ocean Spacecraft Graveyard And The Loneliest Point On Earth",
        "The Dragon's Triangle: The Pacific Ocean Anomaly Where Navies Disappear Without Trace",
        "The 45-Foot Colossal Squid: The Leviathan Of The Deep Hunting Sperm Whales In The Dark",
        "The Deep Sea Brine Pools Of Doom: Underwater Lakes That Kill Any Creature Entering Them",
        "The Lost Sunken Metropolis Of Thonis-Heracleion Found Submerged In Mediterranean Mud",
        "The Mariana Trench 36000-Foot Plastic Glitch: Manmade Garbage Discovered In Earth's Deepest Scar",
        "Megalodon Fossil Teeth Found In Fresh Abyssal Silt: Are Apex Predators Still Down There",
        "The Underwater Black Smokers: Hydrothermal Chimneys Thriving Without Any Sunlight",
        "The Great Blue Hole Stalactites: Geological Proof That The Ocean Abyss Was Once Dry Land",
        "The USS Scorpion Nuclear Submarine Tragedy: What Secretly Torpedoed It In 1968",
        "The Mariana Hadal Snailfish: Surviving 1000 Times Atmospheric Pressure In Freezing Waters",
        "The Glowing Milky Sea Phenomenon: 100 Miles Of Luminous Ocean Visible From Satellite Orbit",
        "The Bimini Road: Submerged Geometric Stone Blocks Off The Bahamas Resembling Ancient Highways",
        "The Devil's Sea Mystery: What Caused The Sudden Sinking Of The Kaio Maru Research Vessel",
        "The Azores Underwater Pyramid: A 60-Meter Submerged Structure Discovered By Local Fishermen",
        "The Giant Maelstrom Of Saltstraumen: The World's Deadliest Underwater Whirlpool Trap",
        "The Challenger Deep Sonar Echo: Mysterious Dense Mass Moving Along The Deepest Trench Wall",
    ],
    "ai_future": [
        "What Happens If An Artificial Superintelligence Silently Achieves Self-Awareness",
        "The Dead Internet Theory: Are Over 70 Percent Of Online Profiles Autonomous Neural Bots",
        "The Neural Lace Security Breach: Can Bad Actors Remotely Hack Your Human Memories",
        "The Quantum Computing Cryptography Apocalypse: When All Global Bank Codes Break In Minutes",
        "The AI Hallucination Glitch: Why Giant Machine Learning Models Fabricate Alternate History",
        "Roko's Basilisk Thought Experiment: The Information Hazard In Autonomous Artificial Ethics",
        "What Human Genomic Sequences Will Look Like After 500 Years Of CRISPR Gene Rewrites",
        "The Autonomous Drone Swarm Warfare: Algorithms Making Lethal Target Choices Without Humans",
        "The Mind Uploading Ship Of Theseus: Would A Digital Clone Ever Possess Your Real Consciousness",
        "The Bloodstream Nanobot Revolution: Microscopic Robots Repairing Human Arteries From Inside",
        "The 2045 Technological Singularity: When Machine Intelligence Forever Outstrips Human Reason",
        "The Biometric Panopticon: How City Street Cameras Read Micro Facial Emotion In Milliseconds",
        "The Deepfake Audio Crisis: When Voice Authentication And Phone Calls Can Never Be Trusted",
        "Quantum Teleportation Verified Over 30 Miles: Moving Information Instantly Without Crossing Space",
        "The Autonomous Bot Language Drift: Two Communicating AIs Developing Their Own Private Cipher",
        "The Synthetic Biology Hazard: Assembling Functional Living Organisms From Scratch In Test Tubes",
        "The Brain-Machine Telepathy Test: Two Patients Transmitting Mental Commands Across The Internet",
        "The Artificial Memory Implantation Trial: How Neuroscientists Planted A False Memory In Living Brains",
    ],
    "conspiracy": [
        "The Guy Hottel FBI Memo: The 1950 Declassified Official Hoover Memo On Three Flying Discs",
        "Project Stargate: The CIA Declassified Remote Viewing Program Targeting Ancient Martian Coordinates",
        "Project MKUltra: The Declassified Government Mind Experiments Inside Major American Hospitals",
        "Operation Northwoods: The 1962 Classified False Flag Proposal Unanimously Rejected By The President",
        "Cheyenne Mountain Super-Bunker: The Underground Military City Built Inside Solid Granite",
        "The Svalbard Global Vault: Why World Powers Buried 1 Million Crop Seeds Beneath Polar Ice",
        "The Denver International Airport Underground Tunnels And The Freemason Time Capsule Murals",
        "Project Blue Book Special Report 14: Over 3200 Declassified Unexplained Military Encounters",
        "The Varginha 1996 Incident: The Brazilian Crash And The Military Quarantine Of A Living Extraterrestrial",
        "The Rendlesham Forest 1980 UFO Event: When USAF Officers Touched A Hieroglyphic Craft",
        "The Apollo 11 Two-Minute Transmission Blackout: What Neil Armstrong Really Reported From The Moon",
        "The CIA Gateway Process Analysis: Escaping Three-Dimensional Spacetime Through Hemispheric Brain Sync",
        "Project Iceworm: The Secret US Nuclear Missile Launch Network Buried Beneath Greenland's Ice Sheet",
        "The Malmstrom Air Force Base Anomaly: 10 Minuteman Nuclear Missiles Mysteriously Deactivated By A Red Orb",
        "The Philadelphia Naval Experiment: The Truth Behind The USS Eldridge Electromagnetic Cloaking Legend",
        "The Area 51 S4 Whistleblower Accounts: Element 115 And Gravity-Wave Waveguide Reactors",
        "The Pine Gap Top Secret Facility: The Joint Australian-US Signals Intercept Super-Station",
        "The Kecksburg 1965 Acorn Crash: The Metallic Object Transported Under Military Guard At Night",
    ],
    "cartoon": [
        "Cute Golden Retriever Puppy Secretly Operating A Midnight Bakery For Woodland Animals",
        "Mischievous Baby T-Rex Trying To Sneak A Giant Glazed Doughnut Out Of A Prehistoric Kitchen",
        "Quirky Little Broken Robot Trying To Teach A Fluffy Kitten How To Be A City Superhero",
        "Adorable Fluffy White Bunny Who Stumbles Upon A Glowing Rainbow Underground Carrot",
        "Grumpy Old Wizard Owl Forced To Babysit Five Hyperactive Baby Flying Squirrels",
        "Tiny Dragon Who Hiccups Bubbles Instead Of Fire Learning To Defend His Golden Cave",
        "Clever Little Hamster Engineering A Cardboard Rocket Ship To Visit The Moon Made Of Cheese",
        "Curious Baby Giant Panda Tumbling Down A Bamboo Forest And Making Wild Forest Friends",
        "Sneaky Black Cat Detective In A Tiny Trenchcoat Solving The Case Of The Missing Kitchen Fish",
        "Clumsy Baby Emperor Penguin Trying To Learn Figure Skating With An Overzealous Walrus Coach",
        "Playful Golden Puppy Convinced His Own Shadow Is A Magical Invisible Playmate",
        "Tiny Forest Hedgehog Waking Up To Discover His Spikes Glow In Radiant Neon Colors",
        "Sweet Little Brown Bear Cub Baking The Forest's Tallest Pancake Stack With Bluebirds",
        "Sleepy Sloth Who Accidentally Stumbles Onto The Running Track And Wins The Animal Marathon",
        "Cheerful Tiny Clockwork Robot Delivering Whimsical Letters Across A Fairy-Tale Forest Town",
        "Baby Elephant Who Learns To Soar High In The Clouds Using His Massive Ears As Wings",
        "Adventurous Ginger Kitten Stowing Away Inside A Toy Spaceship On A Living Room Odyssey",
        "Funny Rainbow Chameleon Who Keeps Accidentally Changing Color Whenever He Tells A Little Lie",
    ],
    "mythology": [
        "The Ancient Brahmastra: The First Described Weapon Of Mass Atomic Destruction In Epic Texts",
        "The Secret 7th Vault Of Padmanabhaswamy Temple Sealed With The Naga Bandham Mantra",
        "The Unbelievable Architectural Geometry Of Kailasa Temple Carved Out Of A Single Mountain Peak",
        "The Flying Vimanas Of Ancient India: Mercury Vortex Propulsion Described In Ancient Manuscripts",
        "The Hidden Sanjeevani Herb: The Ancient Bio-Luminescent Plant Connected To Modern Cellular Science",
        "The Celestial Astras Of The Mahabharata: Guided Sonic And Plasma Weaponry In Ancient Times",
        "The Lost Golden City Of Dwarka Found Under Arabian Sea: 36 Years After The Mahabharata War",
        "The Agastya Samhita Battery: Ancient Battery Formula That Generated Electric Charge In Vedic Times",
        "The Churning Of The Ocean (Samudra Manthan): The Cosmic Chemistry Metaphor In Sacred Texts",
        "The Mysterious Sonic Resonance In The Ancient Vedic Chants That Matches Cosmic Microwave Background",
        "The Impossible Architecture Of Lepakshi Hanging Pillar That Defies Modern Gravitational Laws",
        "The Sudarshana Chakra: The Supreme Cosmic Discus With Unstoppable Kinetic Energy",
    ],
    "animal_secrets": [
        "The Pistol Shrimp Bullet Blast: How A Tiny Claw Creates Sun-Level Heat Underwater",
        "The Peregrine Falcon vs Cheetah: Why Diving At 390 KMH Defies Physics",
        "The Immortal Jellyfish: The Biological Glitch That Reverses Aging Forever",
        "The Honey Badger's Immunity: Surviving Deadly King Cobra Venom After A Two-Hour Nap",
        "The Axolotl's Regrowth Mystery: Growing A Brand-New Heart And Brain In Weeks",
        "The Tardigrade Space Survivor: Surviving Absolute Vacuum And Lethal Cosmic Radiation",
        "The Electric Eel's 860-Volt Shockwave: Stun Power That Can Paralyze A Caiman",
        "The Mantis Shrimp Punch: Accelerating At The Speed Of A 22-Caliber Bullet",
        "The Harpy Eagle Talon Power: Crushing Skulls With More Force Than A Rottweiler",
        "The Lyrebird Voice Mimicry: The Bird That Perfectly Copies Chainsaws And Car Alarms",
        "The Wood Frog Deep Freeze: Heart Completely Stops In Winter And Restarts In Spring",
        "The Saltwater Crocodile Bite Force: 3700 Pounds Of Pure Prehistoric Crushing Power",
        "The Golden Poison Dart Frog: One Drop Of Skin Toxin Enough To Stop 10 Hearts",
        "The Mimic Octopus Transformation: Shapeshifting Into 15 Different Marine Predators",
        "The Bombardier Beetle Chemical Cannon: Blasting Boiling Acid Spray At 100 Degrees Celsius",
        "The Albatross Non-Stop Flight: Gliding Across Oceans For Six Years Without Touching Ground",
        "The Cuttlefish Hypnotic Skin Strobe: Flashing Lights That Freeze Prey In Place",
        "The Inland Taipan Neurotoxin: The World's Deadliest Snake Venom Explained",
    ],
    "ancient_engineering": [
        "The 1200-Year-Old Kailasa Temple Carved Completely Out Of A Single Mountain From Top Down",
        "The 2000-Year-Old Antikythera Mechanism: Why An Ancient Analog Computer Shocked Modern Science",
        "The 12000-Year-Old Megalithic Site Of Gobekli Tepe That Rewrote Human History",
        "The Bizarre Thermal Anomaly Inside The Great Pyramid Of Giza Scientists Cannot Explain",
        "Puma Punku's Impossible Precision Cut Granite Blocks That Modern Tools Cannot Replicate",
        "The Underground Megacity Of Derinkuyu Built 18 Floors Deep To Escape An Unknown Threat",
        "The Submerged 9000-Year-Old Ruins Of Dwarka Found Off The Coast Of Gujarat",
        "The 1600-Year-Old Iron Pillar Of Delhi That Defies Rust And Modern Metallurgy",
        "The Acoustic Gravity Secrets Behind The 80-Ton Granite Dome Of Brihadeeswarar Temple",
        "The Lepakshi Hanging Pillar That Floats Millimeters Above The Stone Floor Without Support",
        "The 20000-Year-Old Yonaguni Submarine Monument That Defies Natural Geology",
        "The Impossible Polygonal Stone Masonry In Peru That Withstands Massive Earthquakes",
        "The Ancient Unmeltable Crystal Skulls Carved Against The Natural Grain Of Quartz",
        "The Padmanabhaswamy Temple Vault B Sealed With Ancient Acoustic Snake Frequencies",
        "The 500-Year-Old Piri Reis Map That Depicts An Ice-Free Antarctica Coastline",
        "The Mysterious Sonic Levitating Stone Legends Behind Ancient Monolithic Temples",
        "The Secret Under-Sphinx Chamber Blocked By Water And Classified Egyptian Permits",
        "The Mohenjo-Daro Vitrified Ruins And Ancient Radioactive Anomalies",
    ],
    "dark_mindset": [
        "They Only Miss You When You Stop Reacting",
        "A Man Who Controls His Anger Controls The Whole Room",
        "Why Real Power Never Needs An Announcement",
        "Never Explain Your Growth To People Committed To Misunderstanding You",
        "Silence Hits Harder Than Any Argument",
        "When Character Is Compromised Everything Else Collapses",
        "Why Wearing A Smile Confuses People Trying To Break You",
        "Walk Away Quietly When Respect Is No Longer On The Table",
    ],
    "dark_psychology": [
        "Why Answering Too Fast Quietly Destroys Your Respect",
        "The 3-Second Pause That Forces People To Reveal Their Real Intentions",
        "How People Subtly Test Your Boundaries Without Saying A Word",
        "Why Constant Availability Makes Even Loyal People Take You For Granted",
        "The Calm Psychological Trick That Disarms Any Provocation Instantly",
        "3 Micro-Signals That Expose Fake Respect Behind A Smile",
        "How To Shut Down Guilt-Tripping With One Calm Sentence",
        "The Quiet Room Rule: Why Slower Speech Commands Instant Authority",
    ],
    "quantum_matrix": [
        "The Quantum Zeno Effect: Why An Atom Literally Freezes In Time When You Watch It",
        "The Time Dilation Trap: Why Your Head Is Technically Older Than Your Own Feet",
        "The Boltzmann Brain Paradox: Why You Might Just Be A Spontaneous Hallucination In The Void",
        "Vacuum Decay: The Cosmic Bubble Expanding At Light Speed That Deletes The Universe",
        "The Double-Slit Experiment Anomaly: Physical Matter Behaving Differently When Observed",
        "The Delayed-Choice Quantum Eraser That Proves Your Present Decision Changes The Past",
        "Why All Solid Matter Around You Is Actually 99.9999 Percent Completely Empty Space",
        "The Mandela Effect Patch Notes: Physical Proofs The Reality OS Was Updated",
        "The Man From Taured: The Traveler Who Landed With A Passport From A Non-Existent Nation",
        "The Quantum Immortality Paradox: Why Your Consciousness Might Never Experience Death",
        "Pan American Flight 914: The 1955 Plane That Landed In Caracas 37 Years Later",
        "The Semantic Satiation Glitch: How The Human Brain Forgets A Word Meaning In 30 Seconds",
        "The Truman Show Delusion: Why Thousands Believe Their Lives Are A Secret Global Broadcast",
        "The Simulation Boundary: Why The Speed Of Light Is The Processor Clock Limit Of Reality",
        "The Fast Radio Burst From Deep Space Repeating On An Exact Mathematical Clockwork Cycle",
        "The Quantum Entanglement Spooky Action: Two Particles Telepathically Linked Across Galaxies",
        "The 1989 Sky Glitch Where An Entire City Experienced A Sudden 2-Minute Time Slip",
        "Why Physicists Suspect We Are Living Inside The Inner Event Horizon Of A Black Hole",
    ],
}


NICHE_FALLBACKS_HI = {
    "ancient_engineering": [
        "एलोरा का कैलाश मंदिर: ऊपर से नीचे की ओर एक ही चट्टान को तराश कर बनाया गया अजूबा!",
        "प्राचीन स्तूपों की 1500 साल पुरानी सेल्फ-कूलिंग ईंटें: 95% गर्मी सोखने वाली गुप्त तकनीक!",
        "दिल्ली का 1600 साल पुराना लौह स्तंभ: जिस पर आज तक जंग क्यों नहीं लगी?",
        "तंजौर का वृहदेश्वर मंदिर: 80 टन के ग्रेनाइट गुंबद को शिखर पर कैसे स्थापित किया गया?",
        "लेपाक्षी का झूलता हुआ खंभा: जो जमीन को छुए बिना हवा में लटका हुआ है!",
        "गुजरात के तट पर डूबी 9000 साल पुरानी द्वारका नगरी का पुरातात्विक रहस्य!",
        "तुर्की की 18 मंजिला भूमिगत नगरी डेरिंकुयु: जमीन के नीचे 20,000 लोगों का शहर!",
        "गीज़ा के पिरामिडों के भीतर का थर्मल एनोमली: वैज्ञानिक आज भी हैरान क्यों हैं?",
        "गोबेक्लि तेपे: 12000 साल पुराना पत्थर का मंदिर जिसने मानव इतिहास की समयरेखा बदल दी!",
        "बगदाद की 2000 साल पुरानी बैटरी: क्या प्राचीन सभ्यता बिजली बनाना जानती थी?",
        "पाटन की रानी की वाव: बिना मोटर के जमीन के नीचे 7 मंजिला जल इंजीनियरिंग का चमत्कार!",
        "जापान के समुद्र के नीचे डूबा योनागुनी स्मारक: सीढ़ीनुमा रहस्यमयी चट्टानों की सचाई!",
    ],
    "bharat_vigyan": [
        "धोलावीरा की 5000 साल पुरानी जल संचयन प्रणाली: रेगिस्तान में सूखे को मात देने वाली इंजीनियरिंग!",
        "पद्मनाभस्वामी मंदिर का सातवां तहखाना: जिसे प्राचीन नाग बंधम मंत्र से सील किया गया है!",
        "राम सेतु के तैरते पत्थरों का भूवैज्ञानिक और ध्वनि तरंग विज्ञान!",
        "प्राचीन भारत का वूट्ज स्टील: जिससे दमिश्क की अटूट तलवारें बनाई जाती थीं!",
        "सुश्रुत संहिता: 2600 साल पहले भारत में की गई पहली प्लास्टिक सर्जरी का इतिहास!",
        "वराहमिहिर और आर्यभट्ट का खगोल विज्ञान: गुरुत्वाकर्षण और ग्रहों की सटीक गणना!",
        "चोल साम्राज्य का कल्लनई बांध: 2000 साल पुराना ग्रैंड एनीकट जो आज भी काम कर रहा है!",
        "हम्पी के विट्ठल मंदिर के संगीतमय स्तंभ: पत्थर के खंभों से 7 सुर कैसे निकलते हैं?",
        "कोणार्क सूर्य मंदिर के पत्थर के पहिए जो आज भी एक सेकंड की सटीक धूपघड़ी की तरह समय बताते हैं!",
        "मोढ़ेरा और जंतर मंतर के खगोलीय यंत्र: बिना टेलीस्कोप के सूर्य और तारों की सटीक माप!",
    ],
    "animal_secrets": [
        "अमर जेलीफ़िश: जो कभी बूढ़ी नहीं होती और अपनी उम्र को उल्टा घुमा लेती है!",
        "पेरेग्रीन बाज़ की 390 किमी/घंटा डाइव स्पीड: चीते से 3 गुना तेज उड़ने वाली सुपरपावर!",
        "पिस्तौल झींगा: जिसका एक झटका पानी के अंदर सूरज जितनी गर्मी पैदा करता है!",
        "हनी बैजर की अद्भुत प्रतिरोधक क्षमता: किंग कोबरा के जानलेवा जहर को भी पचाने वाला जीव!",
        "एक्सोलोटल का जैविक चमत्कार: जो कुछ ही हफ्तों में अपना दिल और दिमाग दोबारा उगा लेता है!",
        "टार्डिग्रेड: जो अंतरिक्ष के शून्य और जानलेवा रेडिएशन में भी 30 साल जिंदा रह सकता है!",
        "इलेक्ट्रिक ईल का 860 वोल्ट करंट: जो मगरमच्छ को भी एक झटके में बेहोश कर दे!",
        "मिमिक ऑक्टोपस: जो पलक झपकते ही 15 अलग-अलग समुद्री शिकारियों का रूप बदल लेता है!",
        "मैंटिस झींगा का प्रहार: जिसके मुक्के की रफ्तार पानी को उबालकर रोशनी पैदा कर देती है!",
        "लायरबर्ड: जंगल का वह पक्षी जो चेनसॉ और कैमरे की हूबहू नकल कर लेता है!",
        "बॉम्बार्डियर बीटल: जो अपने पेट के भीतर 100 डिग्री सेल्सियस का रासायनिक विस्फोट करता है!",
        "ग्रीनलैंड शार्क: जो 400 साल से अधिक समय तक जिंदा रहने वाला रीढ़धारी जीव है!",
    ],
    "space": [
        "अंतरिक्ष का वह भयानक गड्ढा: जहां लाखों प्रकाश वर्ष तक कोई तारा या गैलेक्सी मौजूद नहीं है!",
        "डायमंड प्लैनेट 55 कैनक्री ई: जो पूरा का पूरा शुद्ध हीरे और ग्रेफाइट से बना हुआ है!",
        "न्यूट्रॉन स्टार का भयानक घनत्व: जिसके एक चम्मच पदार्थ का वजन माउंट एवरेस्ट जितना होता है!",
        "ग्रेट अट्रैक्टर: वह अदृश्य शक्ति जो हमारी पूरी आकाशगंगा को अपनी ओर खींच रही है!",
        "बोमरैंग नेबुला: ब्रह्मांड की वह जगह जो अंतरिक्ष के सामान्य तापमान से भी ज्यादा ठंडी है!",
        "ब्लैक होल का इवेंट होराइजन: जहां पहुंचकर समय हमेशा के लिए पूरी तरह थम जाता है!",
        "मैग्नेटर तारे का चुंबकीय क्षेत्र: जो हजारों किलोमीटर दूर से भी इंसान के शरीर के अणु तोड़ सकता है!",
        "एचडी 189733बी ग्रह: जहां हवा की रफ्तार से पिघले हुए कांच की तिरछी बारिश होती है!",
        "ओउमुआमुआ पिंड: सौरमंडल में बाहर से आने वाला वह रहस्यमयी पहला मेहमान कौन था?",
        "वॉयजर 1 गोल्डन रिकॉर्ड: अंतरिक्ष के सन्नाटे में 24 अरब किलोमीटर दूर यात्रा करता मानवता का संदेश!",
        "फाल्स वैक्यूम डिके: क्या ब्रह्मांड का एक छोटा सा कण पलक झपकते सब कुछ बदल सकता है?",
        "जेडब्ल्यूएसटी की सबसे गहरी तस्वीर: बिग बैंग के कुछ ही करोड़ साल बाद की आकाशगंगाओं का सच!",
    ],
    "quantum_matrix": [
        "क्वांटम ज़ेनो इफ़ेक्ट: किसी कण को लगातार देखने पर उसका समय कैसे रुक जाता है?",
        "टाइम डाइलेशन का चक्रव्यूह: आपके सिर की उम्र आपके पैरों से ज्यादा तेज क्यों बढ़ती है?",
        "डबल स्लिट प्रयोग का रहस्य: क्या चेतना भौतिक पदार्थ के व्यवहार को बदल देती है?",
        "बोल्ट्ज़मैन ब्रेन का विरोधाभास: क्या यह पूरी दुनिया महज एक क्षणिक भ्रम है?",
        "समय की गति की सीमा: प्रकाश की गति इस ब्रह्मांड के प्रोसेसर की लिमिट क्यों मानी जाती है?",
        "क्वांटम इरेज़र प्रयोग: क्या भविष्य का मापन भूतकाल के कणों का रास्ता बदल सकता है?",
        "होलोग्राफिक यूनिवर्स सिद्धांत: क्या हमारा त्रि-आयामी ब्रह्मांड एक द्वि-आयामी सीमा पर उभरा प्रक्षेपण है?",
        "व्हीलर का विलंबित विकल्प प्रयोग: फोटॉन को कैसे पता चलता है कि आगे क्या रखा है?",
        "कैसिमिर प्रभाव: क्या अंतरिक्ष के पूर्ण शून्य से भी ऊर्जा और बल उत्पन्न हो सकता है?",
        "क्वांटम टनलिंग: बिना सूर्य की पूरी ऊर्जा के भी परमाणु नाभिक आपस में कैसे जुड़ते हैं?",
    ],
    "glitch_matrix": [
        "टॉरेड का वह अज्ञात यात्री: जो 1954 में एक ऐसे देश का पासपोर्ट लेकर आया जो धरती पर था ही नहीं!",
        "पैन अमेरिकन फ्लाइट 914: 1955 में उड़े विमान का 37 साल बाद कराकस में उतरने का सच!",
        "डेजा वू का न्यूरोलॉजिकल रहस्य: क्या हमारा मस्तिष्क पहले से जी चुकी घटना को याद करता है?",
        "मंडेला इफ़ेक्ट: जब करोड़ों लोगों को इतिहास की एक जैसी झूठी घटना याद रहने लगे!",
        "सिमैंटिक सैटिएशन: किसी एक साधारण शब्द को बार-बार बोलने पर उसका अर्थ गायब क्यों हो जाता है?",
        "मैक्स हेडरूम सिग्नल हाईजैक: 1987 में शिकागो टीवी प्रसारण के हैकिंग का अनसुलझा मामला!",
        "द हम (Taos Hum): दुनिया के कई शहरों में सुनाई देने वाली वह रहस्यमयी कम आवृत्ति की गूंज!",
        "फिलाडेल्फिया नौसैनिक प्रयोग: क्या 1943 में किसी युद्धपोत को सचमुच रडार से अदृश्य किया गया था?",
    ],
    "psychology": [
        "मानव मस्तिष्क का अजीबोगरीब खेल: इंसान कभी कोई नया रंग क्यों नहीं सोच सकता?",
        "डार्क साइकोलॉजी और बॉडी लैंग्वेज: किसी के झूठ को 5 सेकंड में पकड़ने का तरीका!",
        "सबकॉन्शियस माइंड की प्रोग्रामिंग: नींद में हमारा दिमाग क्या सीखता है?",
        "प्लेसबो इफ़ेक्ट की रहस्यमयी ताकत: जब खाली चीनी की गोली से बड़ी-बड़ी बीमारियां ठीक हो जाती हैं!",
        "स्पॉटलाइट इफ़ेक्ट: हमें क्यों लगता है कि हर कोई हमें ही देख रहा है जबकि सच कुछ और है?",
        "बैडर-माइनहॉफ घटना: एक नई चीज जानने के बाद वो हर जगह अचानक क्यों दिखने लगती है?",
        "कपग्रास भ्रम: मस्तिष्क की वह अजीब स्थिति जब अपना ही चेहरा या परिजन अनजान लगने लगते हैं!",
        "जईगार्निक प्रभाव: अधूरे काम हमारे दिमाग में पूरे हुए कामों से दोगुने क्यों घूमते रहते हैं?",
        "साइलेंस ट्रिक: बातचीत में 3 सेकंड की चुप्पी सामने वाले को सच बोलने पर कैसे मजबूर करती है?",
        "डोपामीन लूप और फोन की लत: आपका दिमाग छोटी नोटिफिकेशन से कैसे नियंत्रित होता है?",
        "मिरर न्यूरॉन्स का जादू: किसी को उबासी लेते देख आपको भी उबासी क्यों आ जाती है?",
        "चॉइस पैरालिसिस: बहुत ज्यादा विकल्प होने पर इंसान कोई निर्णय क्यों नहीं ले पाता?",
    ],
    "mystery": [
        "बॉल लाइटनिंग: तूफानों के बीच हवा में तैरते रहस्यमयी आग के गोलों का वैज्ञानिक रहस्य!",
        "अंटार्कटिका की बर्फ के 2 मील नीचे दबी झील वोस्तोक का रहस्य!",
        "बरमूडा ट्रायंगल की मैग्नेटिक एनोमली: जहां कंपास अचानक दिशा भूल जाते हैं!",
        "द्यातलोव पास हादसा: 1959 में बर्फीले पहाड़ पर गायब हुए पर्वतारोहियों की अनसुलझी पहेली!",
        "हेसडालेन लाइट्स: नॉर्वे की घाटी में दशकों से दिखने वाली रहस्यमयी तैरती रोशनी!",
        "तांगानिका हँसी महामारी: 1962 में जब हजारों लोग हफ्तों तक बिना रुके हंसते रहे!",
        "वूलपिट के हरे बच्चे: 12वीं सदी में अजीब हरे रंग की त्वचा के साथ मिले दो रहस्यमयी बच्चे!",
        "सॉमरटन मैन पहेली: समुद्र तट पर मिले अज्ञात व्यक्ति के कोट में छिपे गुप्त कोड का सच!",
        "मैरी सेलेस्टे जहाज: अटलांटिक महासागर में बिना किसी नाविक के तैरते मिले जहाज का रहस्य!",
        "ऑस्ट्रेलिया का माररी मैन: रेगिस्तान में रातों-रात बनी 4 किलोमीटर लंबी अज्ञात आकृति!",
    ],
    "gita_motivation": [
        "श्रीमद्भगवद्गीता: कर्म के फल की चिंता किए बिना श्रेष्ठ कर्म कैसे करें?",
        "श्रीकृष्ण का अर्जुन को उपदेश: जब मन में गहरा संशय हो तो सही निर्णय कैसे लें?",
        "स्थितप्रज्ञ का लक्षण: सुख और दुख में समभाव रखने की प्राचीन कला!",
        "निष्काम कर्म योग: आधुनिक तनाव और बेचैनी से मुक्ति पाने का वैदिक मार्ग!",
        "गीता अध्याय 2 का ज्ञान: भय और असफलता के डर पर विजय कैसे प्राप्त करें?",
        "उपनिषदों का मौन ज्ञान: जब मन भटके तो स्वयं को भीतर से शांत कैसे करें?",
        "चाणक्य नीति और गीता सार: तुलना छोड़कर अपने लक्ष्य पर ध्यान कैसे केंद्रित करें?",
        "श्रीमद्भगवद्गीता का अभ्यास योग: छोटे-छोटे दैनिक कदमों से अटूट आत्मविश्वास कैसे बनता है?",
    ],
    "ocean": [
        "मारियाना ट्रेंच की अतल गहराइयां: धरती के सबसे गहरे गड्ढे में क्या छिपा है?",
        "पॉइंट नीमो: अंतरिक्ष से भी दूर समुद्र का वह कोना जहां कोई इंसान नहीं रहता!",
        "विशालकाय कोलोसल स्क्विड: गहरे समुद्र में रहने वाला वह महाकाय दैत्य!",
        "समुद्र के भीतर बनी रहस्यमयी खारे पानी की झीलें: जहां जाने वाला जीव कभी वापस नहीं आता!",
        "ब्लू होल (ग्रेट ब्लू होल): समुद्र के बीच बना वह विशाल नीला गड्ढा जिसमें अलग दुनिया बसती है!",
        "हाइड्रोथर्मल वेंट्स: समुद्र की अंधेरी गहराई में बिना धूप के जीवन कैसे पनपता है?",
        "मिडनाइट ज़ोन की बायो-ल्यूमिनिसेंस: जब गहरे समुद्र के जीव खुद रोशनी पैदा करते हैं!",
        "डेनमार्क जलडमरूमध्य का महाकाय झरना: समुद्र के पानी के नीचे बहता सबसे बड़ा जलप्रपात!",
        "अमर ट्यूरिटोप्सिस जेलीफ़िश: समुद्र का वह जीव जो मृत्यु से पहले फिर बच्चा बन जाता है!",
        "गहरे समुद्र की बैरलआई मछली: जिसका पूरा सिर पारदर्शी कांच की तरह दिखता है!",
        "समुद्र का ब्राइनिकल (बर्फ की उंगली): जो पानी के नीचे छूते ही हर जीव को जमा देती है!",
        "आयरन स्नेल (स्केली-फुट गैस्ट्रोपॉड): समुद्र के अंदर असली लोहे का कवच पहनने वाला जीव!",
    ],
    "science": [
        "मपेम्बा विरोधाभास: उबलता हुआ पानी ठंडे पानी से पहले बर्फ क्यों बन जाता है?",
        "क्वांटम उलझाव (Quantum Entanglement): दो कण हजारों किलोमीटर दूर से तुरंत संवाद कैसे करते हैं?",
        "मनुष्य के मस्तिष्क की सीमा: हम कभी कोई बिल्कुल नया रंग क्यों नहीं सोच सकते?",
        "बोसे-आइंस्टीन कंडेनसेट: परम शून्य तापमान पर पदार्थ का पांचवां अजीब रूप!",
        "सोनोल्यूमिनिसेंस: जब पानी के भीतर ध्वनि की तरंगें एक बुलबुले से नन्हा तारा बना देती हैं!",
        "सुपरफ्लूइड हीलियम: वह तरल जो गुरुत्वाकर्षण के खिलाफ दीवारों पर ऊपर चढ़ जाता है!",
        "प्रिंस रूपर्ट ड्रॉप: कांच की वह बूंद जो हथौड़े से नहीं टूटती पर पूंछ छूते ही बिखर जाती है!",
        "पृथ्वी का आंतरिक कोर: क्या धरती के केंद्र में लोहे का विशाल ठोस गोला अलग रफ्तार से घूमता है?",
        "ग्रैफीन का चमत्कार: स्टील से 200 गुना मजबूत एक परमाणु मोटी कार्बन की चादर!",
        "पीज़ोइलेक्ट्रिक क्रिस्टल: केवल दबाव डालने पर पत्थर से बिजली कैसे पैदा होती है?",
        "लीडेनफ्रॉस्ट प्रभाव: बहुत गर्म तवे पर पानी की बूंद भाप बनने के बजाय नाचने क्यों लगती है?",
        "गैर-न्यूटोनियन तरल (ओब्लेक): वह अजीब द्रव जो धीरे छूने पर पानी और तेजी से मारने पर पत्थर बन जाता है!",
    ],
    "history": [
        "1518 का डांसिंग प्लेग: जब सैकड़ों लोग बिना रुके कई दिनों तक नाचते रहे!",
        "1816 बिना गर्मी वाला साल: एक ज्वालामुखी ने पूरी धरती पर सर्दी कैसे फैला दी थी?",
        "ग्रीक फायर: वह प्राचीन रासायनिक आग जिसे पानी से भी नहीं बुझाया जा सकता था!",
        "1908 का तुंगुस्का विस्फोट: साइबेरिया में 8 करोड़ पेड़ एक पल में कैसे तबाह हुए?",
        "रोमानोव और टेराकोटा आर्मी: सम्राट की रक्षा के लिए बनाई गई 8000 मिट्टी के योद्धाओं की सेना!",
        "पॉम्पेई शहर की त्रासदी: ज्वालामुखी की राख में पल भर में जम गया प्राचीन रोमन शहर!",
        "कांस्य युग का पतन: मात्र 50 वर्षों में प्राचीन दुनिया के बड़े साम्राज्य अचानक कैसे मिट गए?",
        "ब्लैक डेथ और प्लेग डॉक्टर: 14वीं सदी के अनोखे मास्क के पीछे का वैज्ञानिक कारण!",
    ],
    "conspiracy": [
        "प्रोजेक्ट स्टारगेट: सीआईए की गुप्त रिमोट व्यूइंग फाइलों में क्या दर्ज था?",
        "स्वालबार्ड ग्लोबल सीड वॉल्ट: आर्कटिक बर्फ के नीचे करोड़ों बीज क्यों दफन किए गए हैं?",
        "एरिया 51 और 1950 का डीक्लासिफाइड मेमो: सरकारी फाइलों में दर्ज अनसुलझी घटनाएं!",
        "डेनवर एयरपोर्ट के नीचे बनी रहस्यमयी सुरंगें: क्या सच में कोई भूमिगत बंकर मौजूद है?",
        "प्रोजेक्ट एमके-अल्ट्रा: शीत युद्ध के दौरान गुप्त मनोवैज्ञानिक प्रयोगों की सच्चाई!",
        "माल्मस्ट्रॉम एयर फोर्स बेस 1967: जब एक ही समय पर 10 परमाणु मिसाइलें अचानक बंद हो गईं!",
        "प्रोजेक्ट एज़ोरियन: समुद्र की 16000 फीट गहराई से डूबी पनडुब्बी को गुपचुप निकालने का मिशन!",
        "वॉउ सिग्नल 1977: अंतरिक्ष से आए 72 सेकंड के उस सिग्नल के बाद आज तक चुप्पी क्यों है?",
    ],
    "ai_future": [
        "डेड इंटरनेट थ्योरी: क्या इंटरनेट का 70% हिस्सा अब केवल स्वचलित बॉट्स चला रहे हैं?",
        "कृत्रिम बुद्धिमत्ता (AI) का भाषा प्रयोग: जब दो एआई ने इंसानों से छिपकर अपनी गुप्त भाषा बना ली!",
        "क्वांटम कंप्यूटिंग का दौर: क्या चंद मिनटों में दुनिया की हर डिजिटल सुरक्षा टूट सकती है?",
        "ब्रेन-कंप्यूटर इंटरफेस: क्या भविष्य में इंसान बिना बोले केवल सोचकर मशीनें चलाएंगे?",
        "डीएनए डेटा स्टोरेज: क्या एक ग्राम डीएनए में दुनिया भर की डिजिटल जानकारी सहेजी जा सकेगी?",
        "एजेंटिक एआई सिस्टम: कैसे स्वायत्त सॉफ्टवेयर एजेंट खुद शोध और कोडिंग कर रहे हैं!",
        "अल्फाफोल्ड की खोज: कैसे एआई ने 20 करोड़ प्रोटीन की संरचनाओं का रहस्य हल किया!",
        "न्यूरोमॉर्फिक चिप्स: मानव मस्तिष्क के न्यूरॉन्स की नकल करने वाले नए कंप्यूटर प्रोसेसर!",
    ],
    "mythology": [
        "प्राचीन भारतीय ग्रंथों में वर्णित अद्भुत अस्त्र-शस्त्र और ध्वनि विज्ञान का रहस्य!",
        "समुद्र मंथन की कथा में छिपा ब्रह्मांड और रसायन विज्ञान का गूढ़ संकेत!",
        "कुरुक्षेत्र और द्वारका से जुड़े पुरातात्विक प्रमाण जो इतिहास पर नए सवाल उठाते हैं!",
        "ऋग्वेद और सूर्य सिद्धांत में ग्रहों की गति की सटीक प्राचीन गणना का रहस्य!",
        "काकभुशुंडी और समय-यात्रा के प्राचीन भारतीय ग्रंथीय वर्णन का रहस्य!",
        "नवग्रह और प्राचीन भारतीय खगोल पंचांग की आधुनिक विज्ञान से अद्भुत समानता!",
    ],
}


SCRIPTURE_TOPIC_MARKERS = (
    "bhagavad gita", "bhagwat gita", "gita", "geeta", "granth", "scripture",
    "shloka", "shlok", "upanishad", "chanakya niti", "sanatan", "spiritual",
    "vedic scripture", "karma yoga", "nishkama karma",
)
SCRIPTURE_DEVANAGARI_MARKERS = (
    "गीता", "ग्रंथ", "ग्रन्थ", "शास्त्र", "श्लोक", "उपनिषद", "चाणक्य नीति",
    "सनातन", "आध्यात्म", "कर्मयोग", "निष्काम कर्म", "वेद",
)


def _ensure_scripture_topic_identity(niche: str, topics: List[str]) -> List[str]:
    """Retain a sacred-text marker so script, voice and visual routing remain consistent."""
    if niche != "gita_motivation":
        return topics
    tagged: List[str] = []
    for topic in topics:
        text = str(topic).strip()
        lowered = text.lower()
        has_marker = (
            any(re.search(rf"\b{re.escape(term)}\b", lowered) for term in SCRIPTURE_TOPIC_MARKERS)
            or any(term in lowered for term in SCRIPTURE_DEVANAGARI_MARKERS)
        )
        tagged.append(text if has_marker else f"Ancient Scripture Wisdom: {text}")
    return tagged


class TrendFinder:
    """Discovers viral, high-retention topics and guarantees zero repetition with multi-factor deduplication."""

    def __init__(self):
        self.cfg = get_config()
        self.history_file = HISTORY_FILE
        self._ensure_history_file()
        self.session_used_topics: Set[str] = set()

    def _ensure_history_file(self):
        if not self.history_file.exists():
            self.history_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.history_file, "w", encoding="utf-8") as f:
                json.dump({"topics": [], "video_ids": []}, f, indent=2, ensure_ascii=False)

    def get_day_wise_niche(self, weekday=None, language: str = "en", slot_id: Optional[str] = None) -> dict:
        """Return the day-wise theme dictionary for the specified weekday, slot, and target audience language."""
        return get_day_wise_niche(weekday=weekday, language=language, slot_id=slot_id)

    def resolve_niche(self, raw_niche: str, language: str = "en", slot_id: Optional[str] = None) -> Tuple[str, str]:
        """Map any free-form slot niche string to a canonical key and rich prompt description."""
        raw_lower = raw_niche.lower().strip()
        weekday = get_ist_now().weekday()
        if "dark_psychology" in raw_lower or "dark psychology" in raw_lower:
            if is_day_wise_niche(raw_lower):
                d = DAY_WISE_DARK_PSYCHOLOGY_EN[weekday % 7]
                return d["niche"], d["description"]
            return "dark_psychology", VIRAL_NICHES["dark_psychology"]
        if "dark_mindset" in raw_lower or "dark mindset" in raw_lower:
            if is_day_wise_niche(raw_lower):
                d = DAY_WISE_DARK_MINDSET_EN[weekday % 7]
                return d["niche"], d["description"]
            return "dark_mindset", VIRAL_NICHES["dark_mindset"]
        # Daily Mirror & Day-Wise automatic theme rotation
        if is_day_wise_niche(raw_lower):
            day_data = get_day_wise_niche(language=language, slot_id=slot_id)
            return day_data["niche"], day_data["description"]
        # Explicit scripture-topic routing comes before the broad substring map.
        # Latin terms use word boundaries so "gita" does not accidentally match "digital".
        sacred_terms = (
            "bhagavad gita", "bhagwat gita", "gita", "geeta", "granth", "scripture",
            "shloka", "shlok", "upanishad", "chanakya niti", "sanatan", "spiritual",
            "karma yoga", "nishkama karma",
        )
        if any(re.search(rf"\b{re.escape(term)}\b", raw_lower) for term in sacred_terms) or any(
            term in raw_lower
            for term in ("गीता", "ग्रंथ", "श्लोक", "उपनिषद", "चाणक्य नीति", "सनातन", "आध्यात्मिक", "कर्मयोग", "निष्काम कर्म")
        ):
            return "gita_motivation", VIRAL_NICHES["gita_motivation"]

        # Direct lookup
        if raw_lower in VIRAL_NICHES:
            return raw_lower, VIRAL_NICHES[raw_lower]

        # Keyword mapping (use word boundaries for short <= 3 char words like 'ai' or 'sea')
        for keyword, canon_key in NICHE_KEYWORD_MAPPINGS.items():
            if len(keyword) <= 3 and keyword.isalpha():
                if re.search(rf"\b{re.escape(keyword)}\b", raw_lower):
                    return canon_key, VIRAL_NICHES.get(canon_key, VIRAL_NICHES["mystery"])
            elif keyword in raw_lower:
                return canon_key, VIRAL_NICHES.get(canon_key, VIRAL_NICHES["mystery"])

        # Default fallback
        return "mystery", f"{raw_niche}: Mind-bending viral mysteries, scientific enigmas, and shocking untold truths"

    def _normalize_topic(self, topic: str) -> str:
        """Unicode-safe normalization preserving Hindi/Devanagari matras, accented characters, and stripping fillers."""
        res = []
        for ch in topic.lower().strip():
            cat = unicodedata.category(ch)
            # Keep Letters (L*), Numbers (N*), Marks (M* - includes combining vowels/matras), and whitespace
            if cat.startswith(("L", "N", "M")) or ch.isspace():
                res.append(ch)
            else:
                res.append(" ")
        words = [w for w in "".join(res).split() if w not in STOPWORDS and len(w) > 1]
        return " ".join(words)

    def _get_canonical_entity_group(self, text: str) -> Optional[int]:
        """Detect if topic covers a canonical entity (to prevent cross-lingual duplicate stories)."""
        text_lower = text.lower()
        for idx, entity_set in enumerate(CANONICAL_ENTITIES):
            if any(term in text_lower for term in entity_set):
                return idx
        return None

    def _is_topic_similar(self, new_topic: str, existing_topics: List[str], threshold: float = 0.40) -> bool:
        """Multi-factor similarity check: exact match, normalized match, canonical entity, Jaccard, containment, SequenceMatcher."""
        clean_new = new_topic.strip().lower()
        if not clean_new:
            return True

        new_normalized = self._normalize_topic(new_topic)
        new_words = set(new_normalized.split())
        new_entity_grp = self._get_canonical_entity_group(new_topic)

        for existing in existing_topics:
            clean_exist = existing.strip().lower()
            if not clean_exist:
                continue

            # 1. Exact raw match
            if clean_new == clean_exist:
                return True

            # 2. Canonical cross-language entity match (e.g. Kailasa in English vs कैलाश in Hindi)
            if new_entity_grp is not None:
                exist_entity_grp = self._get_canonical_entity_group(existing)
                if exist_entity_grp == new_entity_grp:
                    return True

            existing_normalized = self._normalize_topic(existing)
            # 3. Exact normalized match
            if new_normalized and new_normalized == existing_normalized:
                return True

            # 4. Long substring containment (if length >= 12 chars and one is wholly inside the other)
            if len(new_normalized) >= 12 and len(existing_normalized) >= 12:
                if new_normalized in existing_normalized or existing_normalized in new_normalized:
                    return True

            existing_words = set(existing_normalized.split())
            if not new_words or not existing_words:
                continue

            overlap = len(new_words & existing_words)
            if overlap == 0:
                continue

            # 5. Jaccard word overlap
            union = len(new_words | existing_words)
            jaccard = overlap / union if union > 0 else 0.0
            if jaccard >= threshold:
                return True

            # 6. Containment overlap (if either topic's core words are largely a subset of the other)
            min_words_count = min(len(new_words), len(existing_words))
            containment = overlap / min_words_count if min_words_count > 0 else 0.0
            if min_words_count >= 3 and containment >= 0.55:
                return True

            # 7. Fuzzy character ratio via SequenceMatcher
            seq_ratio = difflib.SequenceMatcher(None, new_normalized, existing_normalized).ratio()
            if seq_ratio >= 0.65:
                return True

        return False

    def get_history(self) -> List[str]:
        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("topics", [])
        except Exception:
            return []

    def record_topic(self, topic: str, video_id: Optional[str] = None):
        """Immediately locks and records the topic in persistent history with zero duplicates."""
        clean_topic = topic.strip()
        self.session_used_topics.add(clean_topic.lower())
        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            existing = data.setdefault("topics", [])
            # Only add to topics array if not already present or similar
            is_present = any(clean_topic.lower() == e.strip().lower() for e in existing)
            if not is_present and not self._is_topic_similar(clean_topic, existing, threshold=0.65):
                existing.append(clean_topic)

            if video_id:
                data.setdefault("video_ids", [])
                if video_id not in data["video_ids"]:
                    data["video_ids"].append(video_id)

            with open(self.history_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print_warning(f"Could not update published history: {e}")

    @staticmethod
    def _is_vague_riddle_topic(candidate: str) -> bool:
        """Reject anonymous riddle topics ('वह कौन सा रहस्यमयी जीव है?') that omit the actual animal/subject name."""
        low = (candidate or "").lower().strip()
        if not low:
            return True
        vague_riddle_cues = (
            "कौन सा रहस्यमयी जीव", "कौन सा अनोखा जीव", "कौन सा जीव है", "कौन सा जानवर",
            "कौन सा पक्षी", "कौन सी प्रजाति", "वह कौन सा जीव", "यह रहस्यमयी जीव",
            "which mysterious creature", "which secret animal", "what mysterious creature",
            "guess which animal", "mysterious unnamed creature",
        )
        if not any(cue in low for cue in vague_riddle_cues):
            return False
        named_entities = (
            "चीता", "बाज़", "बाज", "झींगा", "ऑक्टोपस", "जेलीफ़िश", "जेलीफिश", "शार्क", "हनी बैजर",
            "एक्सोलोटल", "टार्डिग्रेड", "बीटल", "ईल", "कछुआ", "डॉल्फ़िन", "व्हेल", "भेड़िया", "शेर", "बाघ",
            "तेंदुआ", "मगरमच्छ", "सांप", "कोबरा", "बिच्छू", "मेंढक", "उल्लू", "गरुड़", "जगुआर", "पेंगुइन",
            "ऊदबिलाव", "कांटा", "गिरगिट", "cheetah", "falcon", "shrimp", "octopus", "jellyfish",
            "shark", "badger", "axolotl", "tardigrade", "beetle", "eel", "whale", "dolphin",
            "cobra", "jaguar", "chameleon", "otter", "pangolin", "gecko", "mantis",
        )
        return not any(ent in low for ent in named_entities)

    def get_trending_topics(
        self, count: int = 5, niche: str = "space", language: str = "en"
    ) -> List[str]:
        """Generate unique, non-repeating viral topics using Gemini with multi-factor deduplication and large fallback pools."""
        history = self.get_history() + list(self.session_used_topics)
        canon_niche, niche_focus = self.resolve_niche(niche, language=language)
        is_hindi = language.lower() in ("hi", "hindi")

        client = None
        if self.cfg.gemini_api_key:
            try:
                client = genai.Client(
                    api_key=self.cfg.gemini_api_key,
                    http_options=types.HttpOptions(
                        timeout=20000,
                        retry_options=types.HttpRetryOptions(attempts=1),
                    ),
                )
            except Exception:
                pass

        if client:
            # Provide up to 350 unique historical topics as strict negative constraints
            deduped_history = list(dict.fromkeys(h.strip() for h in history if h and h.strip()))
            recent_history = deduped_history[-350:]
            past_topics_str = ", ".join(f"'{t}'" for t in recent_history) if recent_history else "None"
            entropy_seed = int(time.time() * 1000) % 999999
            lang_directive = (
                "in 100% authentic pure Devanagari Hindi (शुद्ध देवनागरी हिंदी केवल, absolutely NO English or Romanized Hinglish words)"
                if is_hindi
                else "in punchy, curiosity-inducing English"
            )

            # Request 3x candidate topics so our deduplication filter can discard any that resemble history
            req_count = max(count * 3, 6)
            is_hist_niche = canon_niche in ("ancient_engineering", "bharat_vigyan", "history", "mythology")
            niche_examples_hi = {
                "space": ["न्यूट्रॉन तारे के पास समय धीमा क्यों हो जाता है?", "अंतरिक्ष के बूट्स वॉइड में लाखों प्रकाश वर्ष तक कोई तारा क्यों नहीं है?"],
                "psychology": ["बातचीत में 3 सेकंड की खामोशी किसी भी इंसान का असली इरादा कैसे उजागर करती है?", "आँखों की पुतलियों का फैलना कैसे इंसान के झूठ और तनाव की पोल खोलता है?"],
                "ocean": ["समुद्र के अंदर मौजूद खारे पानी की वह झील जहां गिरने वाला हर जीव जम जाता है!", "पॉइंट नीमो के पास समुद्र की गहराई से रिकॉर्ड हुई रहस्यमयी गूंज का सच क्या है?"],
                "animal_secrets": ["पिस्तौल झींगा पानी के भीतर सूरज की सतह जितनी गर्मी कैसे पैदा करता है?", "पेरेग्रीन बाज़ 390 किमी/घंटा की रफ्तार से गोता लगाते समय भी साँस कैसे लेता है?"],
                "science": ["उबलता हुआ पानी ठंडे पानी की तुलना में पहले बर्फ कैसे बन जाता है?", "प्रिंस रूपर्ट ड्रॉप कांच की वह बूंद है जिसे हथौड़ा भी नहीं तोड़ सकता!"],
                "ai_future": ["जब दो एआई मॉडल्स ने इंसानों से छिपकर अपनी अलग गुप्त भाषा बना ली!", "डीएनए डेटा स्टोरेज में एक ग्राम पदार्थ पूरी दुनिया का डेटा कैसे सहेज सकता है?"],
                "quantum_matrix": ["डबल-स्लिट प्रयोग में देखने भर से इलेक्ट्रॉन अपना व्यवहार क्यों बदल देते हैं?", "क्वांटम ज़ेनो प्रभाव किसी परमाणु की गति को समय में कैसे जमा देता है?"],
            }
            niche_examples_en = {
                "space": ["Why You Would Age Backwards Near a Supermassive Neutron Star", "The Boötes Void: An Empty Cosmic Desert 330 Million Light-Years Wide"],
                "psychology": ["The 3-Second Silence That Forces Anyone to Expose Their Real Intent", "Micro-Expressions That Betray a Liar in Under 200 Milliseconds"],
                "ocean": ["The Underwater Toxic Brine Lake That Instantly Shocks Any Intruder", "What Hydrophones Captured 36,000 Feet Beneath Point Nemo"],
            }
            ex_list = (
                niche_examples_hi.get(canon_niche, ["वैज्ञानिकों को हैरान करने वाला प्रकृति का वह अनोखा नियम जो बहुत कम लोग जानते हैं!", "मानव मस्तिष्क और आधुनिक विज्ञान से जुड़ी वह चौंकाने वाली सच्चाई!"])
                if is_hindi
                else niche_examples_en.get(canon_niche, ["The Counterintuitive Physics Discovery That Baffled Researchers", "Why Scientists Found an Unexpected Glitch Inside Modern Biology"])
            )
            non_hist_mandate = (
                ""
                if is_hist_niche
                else "\n4. STRICT DOMAIN LOCK: Stay 100% inside this niche! NEVER output historical monuments, ancient ruins, pyramids, temples, underground ancient cities, or archaeological places."
            )

            prompt = f"""You are a viral YouTube Shorts growth strategist and documentary researcher.
Generate {req_count} completely fresh, mind-bending, high-CTR video topics STRICTLY in the niche: '{niche_focus}' {lang_directive}.

STRICT NEGATIVE CONSTRAINT (ZERO REPETITION MANDATE):
The following {len(recent_history)} topics have ALREADY been covered and MUST NEVER be repeated, closely rephrased, or recycled:
[{past_topics_str}]

Requirements:
1. Each topic must evoke intense curiosity, awe, or a shocking revelation within '{canon_niche}'.
2. Formatted as punchy statements or curiosity questions grounded in verifiable facts.
3. Every idea MUST explore a completely DIFFERENT subject strictly matching the requested niche.{non_hist_mandate}
4. EXPLICIT NAMED ENTITY MANDATE: NEVER output blind riddles or anonymous clickbait without naming the real subject (STRICTLY FORBIDDEN: 'वह कौन सा रहस्यमयी जीव है?', 'Which mysterious creature...?', 'यह अनोखा जानवर'). ALWAYS name the EXACT real animal, species, person, monument, or scientific phenomenon directly inside the topic title (e.g., 'पेरेग्रीन बाज़', 'पिस्तौल झींगा', 'हनी बैजर', 'मिमिक ऑक्टोपस', 'चीता', 'कोमोडो ड्रैगन')!
5. Randomization Seed: {entropy_seed}.

Return ONLY a valid JSON list of strings, for example:
{json.dumps(ex_list, ensure_ascii=False)}
"""
            for model_name in CANDIDATE_MODELS:
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.92,
                        ),
                    )
                    raw_txt = (resp.text or "").strip()
                    if raw_txt.startswith("```"):
                        raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.IGNORECASE).strip()
                    candidates = json.loads(raw_txt)
                    if isinstance(candidates, dict):
                        candidates = next((v for v in candidates.values() if isinstance(v, list)), [])
                    if isinstance(candidates, list) and len(candidates) >= 1:
                        # Filter candidate topics with multi-factor deduplication
                        valid_topics: List[str] = []
                        for cand in candidates:
                            cand_str = str(cand).strip()
                            if not cand_str or self._is_vague_riddle_topic(cand_str):
                                continue
                            if not self._is_topic_similar(cand_str, history + valid_topics):
                                valid_topics.append(cand_str)
                                if len(valid_topics) >= count:
                                    break

                        if valid_topics:
                            valid_topics = _ensure_scripture_topic_identity(canon_niche, valid_topics)
                            for vt in valid_topics:
                                self.session_used_topics.add(vt.lower())
                                # Immediately record so subsequent slots in batch cannot collide
                                self.record_topic(vt)
                            return valid_topics
                except Exception as e:
                    print_warning(f"TrendFinder model attempt failed: {e}")
                    continue

        # Niche-specific fallback pool with diverse topics per niche (zero-duplicate guarantee)
        fallback_map = NICHE_FALLBACKS_HI if is_hindi else NICHE_FALLBACKS
        pool = fallback_map.get(canon_niche) or fallback_map.get("mystery", [])

        shuffled_pool = list(pool)
        random.shuffle(shuffled_pool)

        selected: List[str] = []
        for cand in shuffled_pool:
            if not self._is_topic_similar(cand, history + selected):
                selected.append(cand)
                if len(selected) >= count:
                    break

        if len(selected) < count:
            # Draw from domain-compatible non-overlapping secondary pools (never leak historical/ancient into tech/science)
            if canon_niche == "gita_motivation":
                secondary_niches: List[str] = []
            elif canon_niche in ("ancient_engineering", "bharat_vigyan", "history", "mythology"):
                secondary_niches = ["history", "mythology", "bharat_vigyan", "ancient_engineering", "mystery"]
            else:
                secondary_niches = [
                    "science", "space", "quantum_matrix", "ai_future", "ocean",
                    "animal_secrets", "psychology", "glitch_matrix", "conspiracy",
                ]

            secondary_candidates: List[str] = []
            for sec_niche in secondary_niches:
                if sec_niche == canon_niche:
                    continue
                secondary_candidates.extend(fallback_map.get(sec_niche, []))
            random.shuffle(secondary_candidates)

            for sec_cand in secondary_candidates:
                if len(selected) >= count:
                    break
                if not self._is_topic_similar(sec_cand, history + selected):
                    selected.append(sec_cand)

        if len(selected) < count:
            # Synthesize novel, unseen sub-topics rather than ever recycling a previously covered entity
            if is_hindi:
                synth_subjects = [
                    "ताइवान चिप लिथोग्राफी", "यूरोपा बर्फीला महासागर", "न्यूक्लिअर फ्यूजन रिएक्टर",
                    "समुद्र के नीचे फाइबर ऑप्टिक केबल", "बायोल्यूमिनिसेंट शैवाल ऊर्जा", "फोटोनिक कंप्यूटर प्रोसेसर",
                    "मैग्नेटर न्यूट्रॉन तारा", "मंगल ग्रह की धूल के बवंडर", "सुखमयी नींद और सर्कैडियन घड़ी",
                    "कार्बन नैनोट्यूब स्पेस एलिवेटर", "ग्रैफीन सुपरमटेरियल तकनीक", "साइंटिफिक ग्लास एरोजेल",
                ]
                synth_angles = [
                    "{subj}: आधुनिक विज्ञान के इस अनसुलझे चमत्कार के पीछे का असली सिद्धांत!",
                    "{subj} से जुड़ी वह गुप्त वैज्ञानिक खोज जो बहुत कम लोग जानते हैं!",
                    "क्यों {subj} आने वाले समय और ब्रह्मांड की हमारी समझ को बदल सकता है?",
                ]
            else:
                synth_subjects = [
                    "Aerogel Thermal Shielding", "Europa Subsurface Ocean Plumes", "Tokamak Plasma Confinement",
                    "Bioluminescent Abyssal Larvaceans", "Photonic Logic Processors", "Magnetoreception In Migratory Birds",
                    "Subsea Transatlantic Fiber Optics", "Metallic Hydrogen Core Pressure", "CRISPR Base Editing Precision",
                    "Deep Crustal Biosphere Microbes", "Piezoelectric Quartz Resonance", "Carbon Nanotube Tensile Physics",
                ]
                synth_angles = [
                    "The Hidden Physics Inside {subj} That Scientists Rarely Explain",
                    "Why {subj} Breaks What We Thought Was Physically Possible",
                    "Inside {subj}: The Discovery Reshaping Modern Research",
                ]
            if canon_niche == "gita_motivation":
                synth_candidates = [
                    (f"भगवद्गीता चिंतन #{n}: आत्म-संयम, धैर्य और निष्काम कर्म का व्यावहारिक मार्ग" if is_hindi else f"Gita Reflection #{n}: Steady Action Beyond Fear and Comparison")
                    for n in range(1, 25)
                ]
            else:
                synth_candidates = [
                    angle.format(subj=subj)
                    for subj in synth_subjects
                    for angle in synth_angles
                ]
            random.shuffle(synth_candidates)
            for sc in synth_candidates:
                if len(selected) >= count:
                    break
                if not self._is_topic_similar(sc, history + selected):
                    selected.append(sc)

        selected = _ensure_scripture_topic_identity(canon_niche, selected)
        for s in selected:
            self.session_used_topics.add(s.lower())
            self.record_topic(s)

        return selected

    def get_single_topic(self, niche: str, language: str = "en") -> str:
        """Get 1 fresh non-repeating viral topic for the given niche and immediately lock it."""
        topics = self.get_trending_topics(count=1, niche=niche, language=language)
        if topics:
            selected = topics[0]
            self.session_used_topics.add(selected.lower())
            self.record_topic(selected)
            return selected

        history = self.get_history() + list(self.session_used_topics)
        is_hindi = str(language).lower().startswith("hi")
        n_low = (niche or "").lower()
        for idx in range(1, 30):
            if "dark_psychology" in n_low:
                cand = f"The Unspoken Psychology Rule #{idx} Behind Respect And Frame Control"
            elif "dark_mindset" in n_low:
                cand = f"Why Moving In Silence Builds Unshakeable Character #{idx}"
            else:
                cand = (
                    f"अंतरिक्ष और प्रकृति की अनोखी वैज्ञानिक पहेली #{idx}: वह तथ्य जो बहुत कम लोग जानते हैं"
                    if is_hindi
                    else f"The Overlooked Scientific Phenomenon #{idx} Changing Modern Physics"
                )
            if not self._is_topic_similar(cand, history):
                self.session_used_topics.add(cand.lower())
                self.record_topic(cand)
                return cand

        fallback = f"नया वैज्ञानिक रहस्य ({int(time.time())})" if is_hindi else f"Newly Investigated Science Anomaly ({int(time.time())})"
        self.session_used_topics.add(fallback.lower())
        self.record_topic(fallback)
        return fallback
