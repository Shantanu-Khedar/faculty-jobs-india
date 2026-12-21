#!/usr/bin/env python3
"""Daily checker for university and college faculty notices across India.

1. Reads sources.json and scans each official page (and, when "follow" is
   true, up to 5 recruitment/career/notice pages linked from it on the same
   site). Links whose words look like a faculty-recruitment notice are kept.
2. Opens each not-yet-analysed notice (PDF, or the PDF linked from a notice
   page), reads its text (pdftotext / pypdfium2 / pdfminer; OCR with
   tesseract for scanned PDFs when available) and tags it with the posts,
   subjects, type of appointment and last date it mentions.
3. Writes the result to a JSON file that the website reads.

Two groups of sources:
  --group main   sources GitHub's servers can reach  -> notices.json
                 (runs on GitHub Actions, .github/workflows/update.yml)
  --group india  sources marked "runOn": "india" (they refuse connections
                 from abroad) plus any main source that failed in the last
                 GitHub run -> india.json
                 (runs on a computer in India, .github/workflows/india.yml)
  --push         upload the result file through the GitHub API instead of
                 relying on git (used on the computer in India).

Needs: python package `requests`; for PDFs one of the program `pdftotext`
(poppler-utils) or the packages `pypdfium2` / `pdfminer.six`; optional
`pdftoppm` + `tesseract` for scanned PDFs; optional `truststore`.
"""
import argparse
import base64
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from html.parser import HTMLParser

try:  # use the computer's own certificate store when available (helps behind campus proxies)
    import truststore
    truststore.inject_into_ssl()
except Exception:  # noqa: BLE001
    pass
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES_FILE = os.path.join(HERE, "sources.json")
GROUP_FILES = {"main": "notices.json", "india": "india.json", "all": "notices.json"}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
TIMEOUT = (10, 25)         # seconds to connect, seconds to wait for data
MAX_FOLLOW = 5
WORKERS = int(os.environ.get("SCAN_WORKERS", "32"))   # pages are read in parallel
READ_WORKERS = int(os.environ.get("READ_WORKERS", "24"))
KEEP_DAYS = 150            # forget notices not seen for this many days
ANALYSIS_VERSION = 5       # bump to re-read every notice after changing the tagging rules
ANALYSE_PER_RUN = int(os.environ.get("ANALYSE_PER_RUN", "6000"))   # the time budget usually stops it first
OCR_PER_RUN = int(os.environ.get("OCR_PER_RUN", "150"))
MAX_DOC_BYTES = 15 * 1024 * 1024
TIME_BUDGET = int(os.environ.get("TIME_BUDGET_SECONDS", str(35 * 60)))
START = time.time()

# ---------------------------------------------------------------- matching
INCLUDE = re.compile(
    r"assistant\s*-?\s*prof|asst\.?\s*prof|associate\s*prof|assoc\.?\s*prof|\bprofessors?\b|"
    r"teaching\s+(post|position|faculty|staff|vacanc|cadre)|faculty\s+(recruit|position|post|vacanc|requirement)|"
    r"recruitment\s+of\s+(teachers|faculty)|guest\s+(faculty|lecturer)|extension\s+lecturer|"
    r"ad-?hoc\s+(faculty|teacher|lecturer)|contractual\s+faculty|\blecturers?\b|"
    r"walk[\s-]*in.*(faculty|teach|professor)|rolling\s+advertisement|vidya\s+sambal|"
    r"सहायक\s*(प्रोफ़?ेसर|आचार्य)|सह\s*-?\s*आचार्य|एक्सटेंशन\s*लेक्चरर|अतिथि\s*(प्राध्यापक|संकाय|शिक्षक|व्याख्याता)|विद्या\s*संबल",
    re.I)
EXCLUDE = re.compile(
    r"\bresults?\b|answer\s*key|admit\s*card|e-?admit|roll\s*n|syllabus|scrutiny|short\s*-?\s*list|"
    r"screening|(?<!in)eligible|marks|cut\s*-?\s*off|interview\s+schedule|schedule\s+of\s+(the\s+)?interview|"
    r"document\s+verification|appointment\s+letter|posting|transfer|seniority|promotion|"
    r"career\s+advancement|\bcas\b|joining|attendance|time\s*table|exam(ination)?\s+(date|schedule|centre|center)|"
    r"emeritus|professor\s+of\s+practice\s+lecture|award|felicitat|obituar|condolence|seminar|webinar|conference|"
    r"workshop|lecture\s+series|memorial\s+lecture|admission|ph\.?\s*d\.?\s+(entrance|admission)|tender|quotation|"
    r"non[\s\-–—]*teaching|project\s+(technical|assistant|associate|fellow|staff|scientist|consultant)|"
    r"research\s+(assistant|associate|fellow)|\bjrf\b|\bsrf\b|grievance|select(ed|ion)\s+(list|candidates)|"
    r"final\s+select|list\s+of\s+(selected|candidates|applicants)|application\s+status|selection\s+criteria|"
    r"counsel+ing|knowledge\s+test|additional\s+(duty|charge)|in-?charge|assigning|"
    r"regarding\s+(the\s+)?(appointment|assignment|nomination)\s+of\s+(prof|dr|shri|smt)|appoint(ed|ment\s+of)?\s+prof\.?\s+[a-z]|"
    r"nominat|superannuat|retire|relieving|extension\s+of\s+(service|tenure)|re-?employment|"
    r"provisional\s+answer|objection|hall\s+ticket|call\s+letter|provisional\s+list|wait\s*-?\s*list|"
    r"eligibility\s+list|eligibility_list|regarding\s+(the\s+)?applicants|written\s+test|non[\s\-–—]*faculty|"
    r"screening\s+report|merit\s+(list|panel)|interview\s+result|joining\s+report|vacancy\s+status|feedback|requisition|"
    # not about hiring teachers at all
    r"post-?\s*doc|sponsere?d\s+project|sponsored\s+project|project\s+(code|no\b|number|funded|under|position)|staff\s+nurse|"
    r"non[\s\-–—]*academic|lecture\s+by|internal\s+(faculty|candidates)|serving\s+(regular\s+)?faculty|moving\s+from\s+pay|"
    r"pay\s+fixation|arrears?|pension|(maternity|medical|study|earned|child\s+care)\s+leave|leave\s+(sanction|order)|office\s+order|"
    r"minutes\s+of|meeting\s+of|agenda|inaugurat|congratulat|honou?r(ed|ing)\b|visit\s+of|tour\s+programme|orientation|"
    r"refresher|training\s+programme|internship|scholarship|bursar|endowment|e-?content|\bnoc\b|no\s+objection|invigilat|"
    r"evaluation|designation\s+change|nomenclature|ordinance|work\s*-?\s*load|\bro+ster\b|"
    r"circular\s+(regarding|reg\.?|on|about|for\s+serving)|field\s+investigator|verification\s+of\s+api|"
    r"appointment\s+of\s+(dr|prof|shri|smt|mr|ms)\b|\bas\s+(the\s+)?(chairperson|head|dean|director|co-?ordinator|registrar|"
    r"controller|proctor|warden|convener|nodal|member|principal)\b|^\W*(prof|dr|shri|smt)\.\s*[a-z]|"
    r"read\s+more|press\s+release|discover|fossil|patent|achievement|alumni|felicitation|"
    r"has\s+been\s+(selected|awarded|elected|conferred|appointed|honou?red)|prestigious|\bselected\s+for\b|"
    r"student\s+(club|welfare|council)|students\s+by|distribution\s+of|\bnirf\b|ranking|"
    r"परिणाम|प्रवेश\s*पत्र|उत्तर\s*कुंजी|चयन\s*सूची|मेरिट\s*सूची|पाठ्यक्रम|स्थानांतरण",
    re.I)
# Residency posts at medical colleges are not faculty posts unless the notice also names faculty posts.
RESIDENT = re.compile(r"senior\s+residents?|junior\s+residents?|senior\s+demonstrators?|tutors?\b", re.I)
FACULTY_WORD = re.compile(r"faculty|professor|lecturer", re.I)

# Notices that are not openings but updates for people who already applied
# (interview calls, postponements, lists, scores). The site hides them unless asked.
CHANGE = re.compile(r"postpon|re-?\s*schedul|cancel|discontinu|withdraw", re.I)
UPDATE_STRONG = re.compile(
    r"(?<!of\s)rank\s+lists?|deficien|api\s+scores?|research\s+scores?|"
    r"candidates?\s+(who|to\s+be\s+called|called|shortlisted|provisionally)|called\s+for|applicants?\s+who|applicants?\s+applied|"
    r"lists?\s+of\s+(the\s+)?(eligible\s+|remaining\s+|provisionally\s+\w+\s+)?(candidates|applicants)|status\s+of\s+applications?|"
    r"eligibility\s+status|marks\s+obtained|score\s*card|recommendation|date\s*sheet|edit\s+option|refund|interview\s+(letter|marks)|"
    r"schedule\s+(for|of)\s+(the\s+)?(written|interview|presentation)|presentation\s+and\s+interview|assessment\s+and\s+interview|"
    r"in\s+response\s+to\s+(the\s+)?(advt|advertisement)|programme\s+schedule|selection\s+committee",
    re.I)
WALKIN = re.compile(r"walk[\s-]*in", re.I)
UPDATE_SOFT = re.compile(
    r"interview|presentation|\bpanel\b|regarding\s+(the\s+)?(applications?|applicants?|candidates)|instructions?\b|"
    r"representation|\bfee\b|important\s+(letter|information|notice)\s+(to|for)",
    re.I)
OPENING = re.compile(
    r"advertisement|advt|\badv\b|applications?\s+(are\s+)?(hereby\s+)?invited|invit|recruitment|engagement|vacanc|rolling|"
    r"employment\s+notice|apply|requirement|application\s+form|proforma",
    re.I)
TEXT_OPENING = re.compile(
    r"walk[\s-]*in|applications?\s+(are\s+)?(hereby\s+)?invited|interested\s+(and\s+eligible\s+)?candidates|"
    r"eligible\s+candidates\s+(may|can|are\s+requested)|may\s+(appear|attend)\s+(for|in)\s+(the\s+)?(walk|interview)|"
    r"last\s+date\s+(of|for)\s+(receipt|submission)",
    re.I)
FOLLOW = re.compile(r"recruit|career|\bjobs?\b|vacanc|employment|advertisement|notices?\b|teaching\s+posts|"
                    r"faculty\s+(position|recruit)|opportunit", re.I)

# Posts a notice mentions.
POSTS = [
    ("Assistant Professor", re.compile(r"assistant\s*-?\s*professor|asst\.?\s*prof|assistant\s*(&|and|/|,)\s*associate\s+prof|सहायक\s*(प्रोफ़?ेसर|आचार्य)", re.I)),
    ("Associate Professor", re.compile(r"associate\s*-?\s*professor|assoc\.?\s*prof", re.I)),
    ("Professor", re.compile(r"(?<!assistant )(?<!associate )(?<!asst\. )(?<!asst )\bprofessors?\b(?!\s+of\s+practice)", re.I)),
    ("Guest / contract faculty", re.compile(r"guest\s+(faculty|lecturer|teacher)|contractual\s+(faculty|basis)|on\s+contract|ad-?hoc|extension\s+lecturer|visiting\s+faculty|teaching\s+assistant|vidya\s+sambal|विद्या\s*संबल|अतिथि|एक्सटेंशन\s*लेक्चरर", re.I)),
    ("Lecturer", re.compile(r"\blecturers?\b(?!\s+series)", re.I)),
    ("Librarian", re.compile(r"\b(assistant\s+|deputy\s+)?librarian\b", re.I)),
]
BASIS = [
    ("Regular", re.compile(r"\bregular\s+(basis|post|appointment)|permanent\s+(basis|post)|direct\s+recruitment", re.I)),
    ("Contract", re.compile(r"contract(ual)?\s*(basis)?|on\s+contract", re.I)),
    ("Guest", re.compile(r"guest\s+(faculty|lecturer)|lecture\s+basis|visiting", re.I)),
    ("Ad-hoc / temporary", re.compile(r"ad-?hoc|temporary|stop[\s-]*gap", re.I)),
    # how the post is paid for: self-financing posts (also at aided colleges) are not on the government grant
    ("Self-financing", re.compile(r"self[\s-]*financ|un-?aided\s+(post|basis|course|scheme|programme)|self[\s-]*supporting", re.I)),
    ("Aided post", re.compile(r"grant[\s-]*in[\s-]*aid|(against|on)\s+(the\s+)?(sanctioned\s+)?aided\s+posts?|sanctioned\s+aided", re.I)),
]

# Subjects. "strict" ones are common words, counted only next to post or
# department words so that "Department of Higher Education" etc. don't count.
SUBJECTS = [
    # sciences
    ("Mathematics", r"mathematics|maths\b|applied\s+math", False),
    ("Statistics", r"statistics|biostatistics", False),
    ("Physics", r"physics|astrophysics", False),
    ("Chemistry", r"chemistry", False),
    ("Botany", r"botany|plant\s+science", False),
    ("Zoology", r"zoology|animal\s+science", False),
    ("Biotechnology", r"biotechnology|bio-?technology", False),
    ("Biochemistry", r"biochemistry", False),
    ("Microbiology", r"microbiology", False),
    ("Life Sciences", r"life\s+sciences?|bioscience", False),
    ("Bioinformatics", r"bioinformatics", False),
    ("Environmental Science", r"environmental\s+(science|studies|engineering)", False),
    ("Geology / Earth Science", r"geology|earth\s+science|geophysics|applied\s+geology", False),
    ("Geography", r"geography", False),
    ("Forensic Science", r"forensic\s+science", False),
    ("Home Science", r"home\s+science|food\s+(and|&)\s+nutrition|human\s+development|family\s+(studies|resource)", False),
    ("Food Technology", r"food\s+(technology|science)", False),
    ("Electronics", r"electronics(?!\s+and\s+communication)|electronic\s+science", False),
    ("Instrumentation", r"instrumentation", False),
    ("Energy / Nanotechnology", r"energy\s+(studies|science|engineering)|renewable\s+energy|nano-?\s*(science|technology)", False),
    ("Geoinformatics / Remote Sensing", r"geo-?\s*informatics|remote\s+sensing", False),
    # engineering / computing
    ("Computer Science / IT", r"computer\s+science|\bcse\b|computer\s+applications?|information\s+technology|\bmca\b|\bbca\b|data\s+science|artificial\s+intelligence|machine\s+learning", False),
    ("Electronics & Communication Engg", r"electronics\s+(and|&)\s+communication|\bece\b", False),
    ("Electrical Engineering", r"electrical\s+(and\s+electronics\s+)?engineering|\beee\b|electrical(?=[\w\s,&]{0,40}engineering)", False),
    ("Mechanical Engineering", r"mechanical\s+engineering|mechatronics|mechanical(?=[\w\s,&]{0,40}engineering)", False),
    ("Civil Engineering", r"civil\s+engineering|civil(?=[\w\s,&]{0,40}engineering)", False),
    ("Chemical Engineering", r"chemical\s+engineering|chemical(?=[\w\s,&]{0,30}engineering)", False),
    ("Aerospace Engineering", r"aerospace|aeronautical", False),
    ("Metallurgy & Materials", r"metallurg|materials\s+science", False),
    ("Biomedical Engineering", r"biomedical\s+engineering", False),
    ("Mining Engineering", r"mining\s+engineering|mining\s+(and|&)\s+machinery", False),
    ("Textile / Fashion Technology", r"textile|fashion\s+(technology|design)", False),
    ("Architecture & Planning", r"architecture|planning", True),
    ("Pharmacy", r"pharmac(y|eutics|eutical|ology|ognosy)", False),
    # humanities & social sciences
    ("English", r"english", True),
    ("Hindi", r"hindi", True),
    ("Sanskrit", r"sanskrit", False),
    ("Punjabi", r"punjabi", True),
    ("Urdu", r"urdu", True),
    ("Bengali", r"bengali|bangla", True),
    ("Tamil", r"tamil", True),
    ("Telugu", r"telugu", True),
    ("Kannada", r"kannada", True),
    ("Malayalam", r"malayalam", True),
    ("Marathi", r"marathi", True),
    ("Gujarati", r"gujarati", True),
    ("Odia", r"odia|oriya", True),
    ("Assamese", r"assamese", True),
    ("Persian / Arabic", r"persian|arabic", True),
    ("Foreign Languages", r"french|german|spanish|japanese|chinese|russian|korean", True),
    ("Linguistics", r"linguistics", False),
    ("History", r"history|archaeology", True),
    ("Political Science", r"political\s+science|politics|international\s+relations", False),
    ("Public Administration", r"public\s+administration", False),
    ("Economics", r"economics", False),
    ("Sociology", r"sociology", False),
    ("Psychology", r"psychology", False),
    ("Philosophy", r"philosophy", False),
    ("Social Work", r"social\s+work", False),
    ("Anthropology", r"anthropology", False),
    ("Population Studies / Demography", r"demography|population\s+studies", False),
    ("Defence & Strategic Studies", r"defen[cs]e\s+(and|&)\s+strategic|strategic\s+studies|security\s+studies", False),
    ("Library Science", r"library\s+(and|&)\s+information\s+science|library\s+science", False),
    ("Journalism & Mass Comm.", r"journalism|mass\s+communication|media\s+studies", False),
    ("Music", r"\bmusic\b|vocal|instrumental|tabla", True),
    ("Fine Arts", r"fine\s+arts?|drawing\s+(and|&)\s+painting|visual\s+arts", False),
    ("Performing Arts / Dance / Theatre", r"performing\s+arts|\bdance\b|theatre|dramatics", True),
    ("Physical Education", r"physical\s+education|sports\s+science", False),
    ("Education (B.Ed./M.Ed.)", r"education|b\.?\s*ed\b|m\.?\s*ed\b|teacher\s+education", True),
    ("Law", r"\blaws?\b|legal\s+studies|intellectual\s+property|\bipr\b", True),
    ("Commerce", r"commerce", True),
    ("Management / MBA", r"management|business\s+administration|\bmba\b", True),
    ("Tourism & Hotel Mgmt", r"tourism|hotel\s+management|hospitality", False),
    ("Religious Studies", r"religious\s+studies|guru\s+granth|theology|buddhist\s+studies|islamic\s+studies", False),
    ("Women's Studies", r"women'?s\s+studies|gender\s+studies", False),
    ("Yoga", r"\byoga\b", True),
    # agriculture & veterinary
    ("Agriculture (all branches)", r"agronomy|agricultur|horticulture|entomology|plant\s+pathology|plant\s+breeding|soil\s+science|agricultural\s+economics|extension\s+education|seed\s+science|floriculture|forestry", False),
    ("Veterinary Science", r"veterinary|animal\s+husbandry|livestock", False),
    ("Fisheries", r"fisheries|aquaculture", False),
    ("Dairy Technology", r"dairy", True),
    # health
    ("Medicine (MBBS / MD / MS)", r"anatomy|physiology|pathology|anaesthes|anesthes|general\s+medicine|general\s+surgery|radiology|radio-?diagnosis|paediatric|pediatric|obstetric|gynaecolog|orthopaedic|orthopedic|ophthalmolog|dermatolog|psychiatr|cardiolog|nephrolog|neurolog|urolog|oncolog|gastroenterolog|endocrinolog|pulmonary|community\s+medicine|forensic\s+medicine|emergency\s+medicine|\bent\b|otorhinolaryngolog", False),
    ("Dentistry", r"dental|orthodontic|prosthodontic|periodontic|endodontic|oral\s+(surgery|medicine|pathology)", False),
    ("Nursing", r"nursing", False),
    ("AYUSH (Ayurveda/Homoeo/Unani)", r"ayurved|homoeopath|homeopath|unani|siddha|naturopathy", False),
    ("Physiotherapy & Allied Health", r"physiotherapy|optometry|medical\s+lab|radiotherapy|allied\s+health|occupational\s+therapy", False),
    ("Public Health", r"public\s+health|epidemiolog", False),
]
CONTEXT = r"(?:professor|lecturer|faculty|teacher|department|deptt?\.?|discipline|subject|school|centre|center|in|of|for|-|–|:|\()"
SUBJECT_RX = []
for name, pat, strict in SUBJECTS:
    if strict:
        rx = re.compile(rf"{CONTEXT}\s*(?:the\s+)?(?:{pat})\b|\b(?:{pat})\s*(?:\(|-|–|:|\d|department|deptt)", re.I)
    else:
        rx = re.compile(rf"\b(?:{pat})", re.I)
    SUBJECT_RX.append((name, rx, strict))
# Phrases that use subject words but are not subjects.
NOT_SUBJECT = re.compile(
    r"higher\s+education|department\s+of\s+education|ministry\s+of\s+education|board\s+of\s+(school\s+)?education|"
    r"directorate\s+of\s+(higher\s+)?education|education\s+department|science\s+education\s+and\s+research|"
    r"medical\s+education|technical\s+education|management\s+(information\s+)?system|"
    r"financial\s+management|faculty\s+of\s+law|english\s+version|hindi\s+version|in\s+english|in\s+hindi|"
    r"english\s+(and|&|or)\s+hindi|hindi\s+(and|&|or)\s+english|by-?\s*laws?|law\s+and\s+order|"
    r"history\s+of\s+the\s+(university|institute)|university\s+history",
    re.I)

MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
DATE_RX = re.compile(
    r"(?<![\d.])(?P<d1>\d{1,2})\s*(?P<sep>[./-])\s*(?P<m1>\d{1,2})\s*(?P=sep)\s*(?P<y1>20\d{2}|\d{2})(?!\d)|"
    r"(?P<d2>\d{1,2})(?:st|nd|rd|th)?[\s\-.,/]*(?:day\s+of\s+|of\s+)?(?P<mn2>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?[\s\-.,/']*(?P<y2>20\d{2})|"
    r"(?P<mn3>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(?P<d3>\d{1,2})(?:st|nd|rd|th)?,?\s*(?P<y3>20\d{2})",
    re.I)
# Phrases followed by the last date to apply.
APPLY_BY = re.compile(
    r"last\s+date|closing\s+date|close\s+date|on\s+or\s+before|latest\s+by|not\s+later\s+than|due\s+date|deadline|"
    r"submission\s+of\s+(the\s+)?(duly\s+filled\s+|online\s+|hard\s+copy\s+of\s+(the\s+)?)?(application|form)s?|"
    r"receipt\s+of\s+(the\s+)?(online\s+|filled[\s-]*in\s+|completed\s+|duly\s+filled\s+)?applications?|"
    r"apply\s+(online\s+)?(by|before|till|upto|up\s+to)|(portal|link|registration)\s+(will\s+be\s+|shall\s+be\s+)?(clos\w*|active\s+(till|upto|up\s+to))|"
    r"extended\s+(up\s*to|till|to|until)|applications?\s+(can|may)\s+be\s+(submitted|sent)\s+(till|upto|up\s+to|by)|"
    r"अंतिम\s*(तिथि|तारीख|दिनांक)|अन्तिम\s*(तिथि|तारीख|दिनांक)",
    re.I)
# Phrases followed by the walk-in or interview date.
INTERVIEW_ON = re.compile(
    r"walk[\s-]*in(\s+interview)?|date\s+(and|&)\s+time\s+of\s+(the\s+)?(walk|interview)|date\s+of\s+(the\s+)?(walk|interview)|"
    r"interview\s+(will\s+be\s+(held|conducted)|is\s+scheduled|scheduled|shall\s+be\s+(held|conducted))(\s+on)?|interview\s+on|"
    r"interview\s+date|reporting\s+(time|date)|साक्षात्कार",
    re.I)
# Labels for the date a notice was posted: a window after a last-date or walk-in phrase stops at one of these.
POSTED = re.compile(r"posted\s+on|published\s+on|uploaded\s+on|\bdated\b|\bdt\.|last\s+updated|updated\s+on|date\s+of\s+(issue|publication)", re.I)
STOP_APPLY = re.compile(INTERVIEW_ON.pattern + "|" + POSTED.pattern, re.I)
STOP_INTERVIEW = re.compile(APPLY_BY.pattern + "|" + POSTED.pattern, re.I)
LASTDATE_STRONG = re.compile(APPLY_BY.pattern + "|" + INTERVIEW_ON.pattern, re.I)
WITHIN = re.compile(
    r"within\s+(?P<n>\d{1,2}|seven|ten|fifteen|twenty[\s-]*one|thirty|forty[\s-]*five|sixty)\s*(\(\s*\w+\s*\)\s*)?days\s+"
    r"(from|of|after)\s+(the\s+)?(date\s+of\s+)?(the\s+)?(publication|issue|advertisement|appearance|this\s+(notice|advertisement|notification))",
    re.I)
WITHIN_WORDS = {"seven": 7, "ten": 10, "fifteen": 15, "twentyone": 21, "thirty": 30, "fortyfive": 45, "sixty": 60}
# Phrases followed by the date of the notice itself.
DATED = re.compile(r"\b(dated|dt\.|date\s+of\s+(issue|publication|advertisement|notification)|issue\s+date|"
                   r"published\s+on|posted\s+on|uploaded\s+on|notification\s+date|last\s+updated(\s+on)?|updated\s+on|date)\b|"
                   r"दिनांक|दिनाँक|तिथि", re.I)
NOT_DATED = re.compile(r"(last|closing|close|due|final|end|expiry|extended|start|opening|interview|walk[\s-]*in|birth|"
                       r"submission|receipt|joining|reporting|exam\w*|test|अंतिम|अन्तिम|साक्षात्कार)\W*$", re.I)
NOT_DATED_AFTER = re.compile(r"^\s*(of\s+(the\s+)?)?(interview|walk|birth|submission|receipt|joining|reporting|exam|test|"
                             r"commencement|start|closing|last)", re.I)
ROLLING = re.compile(r"rolling\s+(advertisement|advt|recruitment|basis)|open\s+throughout\s+the\s+year|round\s+the\s+year", re.I)
HINDI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
HINDI_MONTHS = [("जनवरी", "January"), ("फरवरी", "February"), ("फ़रवरी", "February"), ("मार्च", "March"), ("अप्रैल", "April"),
                ("मई", "May"), ("जून", "June"), ("जुलाई", "July"), ("अगस्त", "August"), ("सितंबर", "September"),
                ("सितम्बर", "September"), ("अक्टूबर", "October"), ("अक्तूबर", "October"), ("नवंबर", "November"),
                ("नवम्बर", "November"), ("दिसंबर", "December"), ("दिसम्बर", "December")]
LASTDATE_WEAK = re.compile(r"\bup\s*to\b|\bupto\b|\btill\b|\bbefore\b|\bby\b", re.I)


# ---------------------------------------------------------------- fetching
BLOCK_TAGS = {"tr", "li", "p", "dd", "dt", "h1", "h2", "h3", "h4", "h5", "h6", "td"}


class LinkParser(HTMLParser):
    """Collects (link text, href, text of the surrounding row/item) for every <a>.

    The row/item text is used only when that row holds few links, so that
    navigation menus don't lend their words to every link inside them."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self._href, self._title, self._text = [], None, "", []
        self._blocks = []            # stack of [tag, [text parts], [link count]]
        self._skip = 0
        self._block = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
            return
        if tag in BLOCK_TAGS:
            # a <td> inside a <tr> shares the row's text
            if not (tag == "td" and self._blocks and self._blocks[-1][0] == "tr"):
                self._blocks.append([tag, [], [0]])
        if tag == "a":
            a = dict(attrs)
            self._href, self._title, self._text = a.get("href"), a.get("title") or "", []
            self._block = self._blocks[-1] if self._blocks else None
            if self._block is not None:
                self._block[2][0] += 1

    def handle_data(self, data):
        if self._skip:
            return
        if self._blocks:
            self._blocks[-1][1].append(data)
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip = max(0, self._skip - 1)
            return
        if tag == "a" and self._href is not None:
            text = " ".join(" ".join(self._text).split())
            self.links.append([text or self._title.strip(), self._href, self._block])
            self._href = None
        if tag in BLOCK_TAGS and self._blocks:
            for i in range(len(self._blocks) - 1, -1, -1):
                if self._blocks[i][0] == tag:
                    del self._blocks[i:]
                    break

    def results(self):
        out = []
        for text, href, block in self.links:
            ctx = ""
            if block is not None and block[2][0] <= 3:
                ctx = " ".join(" ".join(block[1]).split())[:400]
            out.append((text, href, ctx))
        return out


class TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"})


class LegacySSLAdapter(requests.adapters.HTTPAdapter):
    """For old government servers: allows legacy TLS renegotiation and weak keys, no certificate check."""

    def init_poolmanager(self, *args, **kwargs):
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        except ssl.SSLError:
            pass
        try:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                ctx.minimum_version = ssl.TLSVersion.TLSv1
        except (ValueError, AttributeError):
            pass
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


LEGACY = requests.Session()
LEGACY.headers.update(SESSION.headers)
LEGACY.mount("https://", LegacySSLAdapter())


def _get(url, stream=False):
    try:
        return SESSION.get(url, timeout=TIMEOUT, stream=stream)
    except requests.exceptions.SSLError:
        # Many government sites have broken certificate chains or very old TLS settings.
        try:
            return SESSION.get(url, timeout=TIMEOUT, stream=stream, verify=False)
        except requests.exceptions.SSLError:
            return LEGACY.get(url, timeout=TIMEOUT, stream=stream, verify=False)


def get(url, stream=False):
    try:
        r = _get(url, stream)
    except requests.exceptions.ConnectionError:
        if not url.startswith("http://"):
            raise
        r = _get("https://" + url[len("http://"):], stream)   # some college sites no longer answer on plain http
    r.raise_for_status()
    return r


def fetch_page(url):
    r = get(url)
    ctype = r.headers.get("content-type", "")
    if "charset" not in ctype.lower():
        r.encoding = r.apparent_encoding or "utf-8"
    if "html" not in ctype and "<a" not in r.text[:5000].lower():
        raise ValueError(f"not an HTML page ({ctype})")
    return r.url, r.text


def links_on(page_url, html):
    p = LinkParser()
    try:
        p.feed(html)
    except Exception:  # noqa: BLE001
        pass
    out = []
    for text, href, ctx in p.results():
        if not href or href.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        absu = urllib.parse.urljoin(page_url, href.strip())
        if absu.startswith(("http://", "https://")):
            out.append((text, absu, ctx))
    return out


GENERIC = re.compile(r"(click\s+here|download|view|read\s+more|details?|pdf|new|link|here|apply(\s+online)?|"
                     r"advertisement|notification|notice|corrigendum|addendum|english|hindi|more|open|\d+(\.\d+)?\s*(kb|mb))\W*", re.I)


def label_for(text, url, ctx=""):
    """Words to judge a link by: its own text, else its row/item's text, else its file name."""
    name = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
    name = re.sub(r"[_\-+]+", " ", name.rsplit(".", 1)[0])
    own = text if text and len(text) > 3 and not GENERIC.fullmatch(text) else ""
    if own and is_notice(own):
        return own
    if ctx and len(ctx) > len(own) and is_notice(ctx):
        return ctx
    if own:
        return own
    return f"{text} – {name}".strip(" –") if text else name


def tidy(label):
    """Drop serial numbers, 'click here'-style words and file sizes from a label."""
    t = re.sub(r"^\s*(\d+|[ivx]+)\s*[.)]?\s+", "", label, flags=re.I)
    t = re.sub(r"\s*\(?\b\d+(\.\d+)?\s*(kb|mb)\)?", "", t, flags=re.I)
    t = re.sub(r"(\s*[-–|:]?\s*(click\s+here|download|view|read\s+more|apply\s+online|new|pdf|link|here)\W*)+$", "", t, flags=re.I)
    return " ".join(t.split())


YEAR_RX = re.compile(r"(?<!\d)(20[12]\d)(?!\d)")


def year_hint(*texts):
    years = [int(y) for t in texts if t for y in YEAR_RX.findall(t)]
    years = [y for y in years if 2010 <= y <= 2035]
    return max(years) if years else None


def is_notice(label):
    norm = re.sub(r"[_+]+", " ", label)
    if not INCLUDE.search(norm) or EXCLUDE.search(norm):
        return False
    if RESIDENT.search(norm) and not FACULTY_WORD.search(norm):
        return False
    return True


def stage_of(title, text=""):
    """'opening' for a notice one can still apply to, 'update' for news meant for those who already applied."""
    t = re.sub(r"[_+]+", " ", title)
    if CHANGE.search(t) or UPDATE_STRONG.search(t):
        return "update"
    if WALKIN.search(t):
        return "opening"
    if UPDATE_SOFT.search(t) and not OPENING.search(t):
        return "opening" if text and TEXT_OPENING.search(" ".join(text[:6000].split())) else "update"
    return "opening"


def site_key(u):
    h = (urllib.parse.urlparse(u).hostname or "").lower()
    parts = h.split(".")
    n = 3 if h.endswith((".ac.in", ".gov.in", ".edu.in", ".org.in", ".nic.in", ".res.in", ".co.in")) else 2
    return ".".join(parts[-n:])


# .ac.in addresses that the registry (ERNET) has suspended, e.g. when a college did not renew
# its domain, point to these addresses instead of the college's server.
LAPSED_IPS = {"127.0.0.1", "::1", "144.16.2.130"}


def lapsed(url):
    host = urllib.parse.urlparse(url).hostname or ""
    try:
        ips = {a[4][0] for a in socket.getaddrinfo(host, 80, proto=socket.IPPROTO_TCP)}
    except Exception:  # noqa: BLE001
        return False
    return bool(ips) and ips <= LAPSED_IPS


def scan_source(src):
    res = {"name": src["name"], "state": src["state"], "type": src.get("type", ""), "url": src["url"],
           "district": src.get("district", ""),
           "ok": False, "error": "", "pagesChecked": 0, "matches": 0, "found": [], "pagesRead": []}
    try:
        final_url, html = fetch_page(src["url"])
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {str(e)[:150]}"
        if isinstance(e, requests.exceptions.ConnectionError) and lapsed(src["url"]):
            res["error"] = "Website offline: the college's web address has lapsed (not renewed)"
        return res
    res["ok"] = True
    pages = [(final_url, html)]
    # "pages": the site's own recruitment / notice pages, always read as well
    extra = [u for u in src.get("pages", []) if u and u != final_url]
    if src.get("follow") or extra:
        seen, follow = {final_url, *extra}, list(extra)
        for text, u, _ctx in (links_on(final_url, html) if src.get("follow") else []):
            if len(follow) >= MAX_FOLLOW + len(extra):
                break
            low = u.lower().split("?")[0]
            if u in seen or site_key(u) != site_key(final_url) or low.endswith((".pdf", ".jpg", ".jpeg", ".png", ".doc", ".docx", ".xls", ".xlsx", ".zip")):
                continue
            if FOLLOW.search(text or "") or FOLLOW.search(urllib.parse.urlparse(u).path):
                seen.add(u)
                follow.append(u)
        t0 = time.time()
        for u in follow:
            if time.time() - t0 > 90:      # don't let one slow site hold up the whole check
                break
            try:
                pages.append(fetch_page(u))
            except Exception:  # noqa: BLE001
                pass
    found = {}
    for page_url, page_html in pages:
        res["pagesChecked"] += 1
        for text, u, ctx in links_on(page_url, page_html):
            label = label_for(text, u, ctx)
            if not is_notice(label):
                continue
            label = tidy(label) or label
            key = hashlib.sha1((u + "|" + label.lower()).encode()).hexdigest()[:14]
            f = {"id": key, "title": label[:240], "url": u, "page": page_url,
                 "yearHint": year_hint(label, urllib.parse.unquote(u))}
            c = " ".join((ctx or "").split())
            if c and c != label and DATE_RX.search(norm_text(c)):
                f["context"] = c[:300]      # the row/item around the link: often holds its dates
            found[key] = f
    res["pagesRead"] = [u for u, _h in pages]
    res["found"] = list(found.values())
    res["matches"] = len(found)
    return res


# ---------------------------------------------------------------- reading notices
def run(cmd, timeout=120):
    return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)


PDFIUM_LOCK = threading.Lock()   # pdfium is not thread-safe


def pdf_text_plain(path):
    """Text of the first 8 pages, with whichever PDF reader is available."""
    if shutil.which("pdftotext"):
        p = run(["pdftotext", "-layout", "-l", "8", path, "-"])
        return p.stdout.decode("utf-8", "ignore")
    try:
        import pypdfium2 as pdfium
        parts = []
        with PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(path)
            try:
                for i in range(min(len(pdf), 8)):
                    page = pdf[i]
                    tp = page.get_textpage()
                    parts.append(tp.get_text_range())
                    tp.close()
                    page.close()
            finally:
                pdf.close()
        return "\n".join(parts)
    except ImportError:
        pass
    except Exception:  # noqa: BLE001
        return ""
    try:
        from pdfminer.high_level import extract_text
        return extract_text(path, maxpages=8)
    except Exception:  # noqa: BLE001
        return ""


_TESS_LANGS = None


def tesseract_langs():
    global _TESS_LANGS
    if _TESS_LANGS is None:
        _TESS_LANGS = "eng"
        try:
            out = run(["tesseract", "--list-langs"], timeout=30).stdout.decode("utf-8", "ignore")
            if re.search(r"^hin$", out, re.M):
                _TESS_LANGS = "eng+hin"     # many Haryana and Punjab notices are in Hindi
        except Exception:  # noqa: BLE001
            pass
    return _TESS_LANGS


def vision_ok():
    """On a Mac, macOS's own text recognition (through the ocrmac package) can read scanned PDFs."""
    if sys.platform != "darwin":
        return False
    try:
        import ocrmac  # noqa: F401
        import pypdfium2  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def can_ocr():
    return bool(shutil.which("pdftoppm") and shutil.which("tesseract")) or vision_ok()


VISION_LOCK = threading.Lock()


def ocr_vision(path, pages=3):
    import pypdfium2 as pdfium
    from ocrmac import ocrmac
    images = []
    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(path)
        try:
            for i in range(min(len(pdf), pages)):
                page = pdf[i]
                images.append(page.render(scale=2.2).to_pil())
                page.close()
        finally:
            pdf.close()
    parts = []
    for img in images:
        with VISION_LOCK:
            res = ocrmac.OCR(img, recognition_level="accurate").recognize()
        # top to bottom, then left to right (Vision's boxes start at the bottom-left corner)
        res.sort(key=lambda r: (-round(r[2][1] + r[2][3], 2), r[2][0]))
        parts.append("\n".join(r[0] for r in res))
    return "\n".join(parts)


def pdf_text(path, allow_ocr):
    text, used_ocr = pdf_text_plain(path), False
    if len(re.sub(r"\s+", "", text)) < 200 and allow_ocr and can_ocr():
        if shutil.which("pdftoppm") and shutil.which("tesseract"):
            with tempfile.TemporaryDirectory() as td:
                run(["pdftoppm", "-r", "150", "-f", "1", "-l", "3", "-png", path, os.path.join(td, "p")], timeout=180)
                parts = []
                for img in sorted(os.listdir(td)):
                    p = run(["tesseract", os.path.join(td, img), "-", "-l", tesseract_langs()], timeout=240)
                    parts.append(p.stdout.decode("utf-8", "ignore"))
                text = "\n".join(parts)
        else:
            try:
                text = ocr_vision(path)
            except Exception as e:  # noqa: BLE001
                print(f"  OCR failed: {type(e).__name__}: {str(e)[:120]}")
        used_ocr = True
    return text, used_ocr


def pdf_meta_date(path):
    """The date the PDF file says it was made (a weaker clue to when the notice was issued)."""
    try:
        if shutil.which("pdfinfo"):
            out = run(["pdfinfo", "-isodates", path], timeout=30).stdout.decode("utf-8", "ignore")
            m = re.search(r"^CreationDate:\s*(\d{4})-(\d{2})-(\d{2})", out, re.M) or \
                re.search(r"^ModDate:\s*(\d{4})-(\d{2})-(\d{2})", out, re.M)
        else:
            import pypdfium2 as pdfium
            with PDFIUM_LOCK:
                pdf = pdfium.PdfDocument(path)
                try:
                    meta = pdf.get_metadata_dict()
                finally:
                    pdf.close()
            raw = meta.get("CreationDate") or meta.get("ModDate") or ""
            m = re.search(r"(\d{4})(\d{2})(\d{2})", raw)
        if m:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except Exception:  # noqa: BLE001
        pass
    return ""


def download(url):
    r = get(url, stream=True)
    data = b""
    for chunk in r.iter_content(65536):
        data += chunk
        if len(data) > MAX_DOC_BYTES:
            raise ValueError("document too large")
    return r, data


def is_pdf_data(r, data, url):
    ctype = (r.headers.get("content-type") or "").lower()
    return "pdf" in ctype or data[:5] == b"%PDF-" or url.lower().split("?")[0].endswith(".pdf")


def read_pdf_bytes(data, allow_ocr):
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fh:
        fh.write(data)
        path = fh.name
    try:
        text, ocr = pdf_text(path, allow_ocr)
        return text, ocr, pdf_meta_date(path)
    finally:
        os.unlink(path)


ADVT_WORD = re.compile(r"advt|advertisement|notification|notice|detail|recruit|vacanc|faculty|professor|lecturer", re.I)


def words_of(text):
    return {w for w in re.findall(r"[a-z]{4,}", (text or "").lower())}


def notice_pdf_on_page(page_url, html, title=""):
    """The advertisement PDF on a notice's own web page: the PDF link whose words match the notice's
    title, or, if the page holds a single notice (few PDFs on it), its advertisement PDF."""
    pdfs = []
    for text, u, _ctx in links_on(page_url, html):
        low = u.lower().split("?")[0]
        if low.endswith(".pdf") and u not in [p[1] for p in pdfs]:
            pdfs.append((text, u))
    tw = words_of(title)
    if pdfs and len(tw) >= 3:
        best = max(pdfs, key=lambda p: len(tw & words_of(p[0])))
        if len(tw & words_of(best[0])) >= max(3, int(len(tw) * 0.6)):
            return best[1]
    if not pdfs or len(pdfs) > 6:
        return None
    for text, u in pdfs:
        label = f"{text} {urllib.parse.unquote(u.rsplit('/', 1)[-1])}"
        if ADVT_WORD.search(label) and not EXCLUDE.search(label):
            return u
    return pdfs[0][1] if len(pdfs) == 1 else None


def near_title(text, title, span=1800):
    """The part of a web page around a notice's title (pages carry menus and other notices too)."""
    words = re.findall(r"\w+", title or "")
    for n in (7, 5, 3):
        if len(words) < n:
            continue
        m = re.search(r"\W+".join(re.escape(w) for w in words[:n]), text, re.I)
        if m:
            return text[max(0, m.start() - 300): m.start() + span]
    return ""


def read_notice(url, allow_ocr, title=""):
    """Return a dict: text, kind, ocr, pdf_url, pdfDate, httpDate for a notice link.

    kind is "pdf" (the link is the PDF), "html+pdf" (a notice page whose
    advertisement PDF was read), "html" (a web page; only its title is trusted)
    or the file type."""
    r, data = download(url)
    ctype = (r.headers.get("content-type") or "").lower()
    out = {"text": "", "kind": ctype.split(";")[0] or "other", "ocr": False, "pdf_url": "", "pdfDate": "",
           "httpDate": http_date(r.headers.get("last-modified", ""))}
    if is_pdf_data(r, data, url):
        text, ocr, meta = read_pdf_bytes(data, allow_ocr)
        out.update(text=text, kind="pdf", ocr=ocr, pdf_url=url, pdfDate=meta)
        return out
    if "html" in ctype or data[:200].lower().find(b"<html") >= 0 or b"<a" in data[:4000].lower():
        html = data.decode(r.encoding or "utf-8", "ignore")
        pdf_url = notice_pdf_on_page(r.url, html, title)
        if pdf_url:
            try:
                r2, data2 = download(pdf_url)
                if is_pdf_data(r2, data2, pdf_url):
                    text, ocr, meta = read_pdf_bytes(data2, allow_ocr)
                    out.update(text=text, kind="html+pdf", ocr=ocr, pdf_url=pdf_url, pdfDate=meta,
                               httpDate=http_date(r2.headers.get("last-modified", "")) or out["httpDate"])
                    return out
            except Exception:  # noqa: BLE001
                pass
        tp = TextParser()
        tp.feed(html)
        out.update(text=" ".join(" ".join(tp.parts).split()), kind="html", httpDate="")
        return out
    return out


def parse_date(m):
    g = m.groupdict()
    try:
        if g.get("d1"):
            d, mo, y = int(g["d1"]), int(g["m1"]), int(g["y1"])
            if y < 100:
                if not 18 <= y <= 35:
                    return None
                y += 2000
        elif g.get("d2"):
            d, mo, y = int(g["d2"]), MONTHS[g["mn2"][:3].lower()], int(g["y2"])
        else:
            mo, d, y = MONTHS[g["mn3"][:3].lower()], int(g["d3"]), int(g["y3"])
        return dt.date(y, mo, d)
    except Exception:  # noqa: BLE001
        return None


def norm_text(text):
    """One line of text with Hindi digits and month names in English, for reading dates."""
    t = " ".join((text or "").split()).translate(HINDI_DIGITS)
    if re.search(r"[\u0900-\u097F]", t):
        for hi, en in HINDI_MONTHS:
            t = t.replace(hi, en)
    return t


def dates_in(text, lo=None, hi=None):
    for m in DATE_RX.finditer(text):
        d = parse_date(m)
        if d and (lo is None or d >= lo) and (hi is None or d <= hi):
            yield d, m.start(), m.end()


def dates_after(text, key_rx, lo, hi, window=130, stop_rx=None):
    """For each phrase matched by key_rx, the first date shortly after it."""
    out = []
    for k in key_rx.finditer(text):
        win = text[k.end(): k.end() + window]
        if stop_rx is not None:
            s2 = stop_rx.search(win)
            if s2 and s2.start() > 0:
                win = win[: s2.start()]
        for d, _a, _b in dates_in(win, lo, hi):
            out.append(d)
            break
    return out


def find_last_date(text, seen_on):
    """Best guess at the last date to apply (or the walk-in date): the latest date shortly after a
    'last date'-type phrase. Old dates are kept on purpose: they let the site mark old notices as closed."""
    lo, hi = dt.date(2010, 1, 1), seen_on + dt.timedelta(days=400)
    t = norm_text(text)
    for key in (LASTDATE_STRONG, LASTDATE_WEAK):
        found = dates_after(t, key, lo, hi, 160)
        if found:
            return max(found).isoformat()
    return ""


def text_dates(text, seen_on):
    """Dates a notice's own text gives: last date to apply, walk-in/interview date, 'within N days',
    the date the notice is dated, and the first date in its heading."""
    t = norm_text(text)
    lo, hi = dt.date(2012, 1, 1), seen_on + dt.timedelta(days=400)
    out = {}
    apply_by = dates_after(t, APPLY_BY, lo, hi, 130, STOP_APPLY)
    if apply_by:
        out["tLast"] = max(apply_by).isoformat()
    intv = dates_after(t, INTERVIEW_ON, lo, hi, 110, STOP_INTERVIEW)
    if intv:
        out["tIntv"] = max(intv).isoformat()
    m = WITHIN.search(t)
    if m:
        n = m.group("n").lower().replace(" ", "").replace("-", "")
        n = int(n) if n.isdigit() else WITHIN_WORDS.get(n)
        if n and 3 <= n <= 90:
            out["tWithin"] = n
    # the notice's own date: "Dated 12.05.2026", "Date: 12/05/2026", "दिनांक 12.05.2026"
    nd_hi = seen_on + dt.timedelta(days=3)
    labelled = []
    for k in DATED.finditer(t):
        if NOT_DATED.search(t[max(0, k.start() - 32): k.start()]) or NOT_DATED_AFTER.search(t[k.end(): k.end() + 30]):
            continue
        for d, _a, _b in dates_in(t[k.end(): k.end() + 28], lo, nd_hi):
            labelled.append((k.start(), d))
            break
    if labelled:
        head = [d for pos, d in labelled if pos < 1500]
        tail = [d for pos, d in labelled if pos >= len(t) - 1500]
        out["tDated"] = (head[0] if head else tail[-1] if tail else labelled[0][1]).isoformat()
    # the first date in the heading that isn't a last / interview date
    for d, a, _b in dates_in(t[:700], lo, nd_hi):
        before = t[max(0, a - 90): a]
        if APPLY_BY.search(before) or INTERVIEW_ON.search(before):
            continue
        out["tFirst"] = d.isoformat()
        break
    if ROLLING.search(t[:4000]):
        out["rolling"] = True
    return out


URL_DAY = [
    re.compile(r"(?<!\d)(?P<y>20[12]\d)[-_.]?(?P<m>0[1-9]|1[0-2])[-_.]?(?P<d>0[1-9]|[12]\d|3[01])(?!\d)"),
    re.compile(r"(?<!\d)(?P<d>0[1-9]|[12]\d|3[01])[-_.]?(?P<m>0[1-9]|1[0-2])[-_.]?(?P<y>20[12]\d)(?!\d)"),
    re.compile(r"(?<![a-z\d])(?P<d>[0-3]?\d)[-_ ]?(?P<mn>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[-_ ,]*(?P<y>20[12]\d)(?!\d)", re.I),
    re.compile(r"(?<![a-z])(?P<mn>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[-_ ]?(?P<d>[0-3]?\d),?[-_ ]+(?P<y>20[12]\d)(?!\d)", re.I),
]
URL_MONTH = [
    re.compile(r"/(?P<y>20[12]\d)[/-](?P<m>0[1-9]|1[0-2])(?:/|$)"),
    re.compile(r"(?<![a-z])(?P<mn>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[-_ /]?(?P<y>20[12]\d)(?!\d)", re.I),
    re.compile(r"/(?P<y>20[12]\d)/(?P<mn>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*/", re.I),
]
EPOCH = re.compile(r"(?<!\d)(1[5-8]\d{8})(?:\d{3})?(?!\d)")


def url_dates(url, seen_on):
    """(date, 'day' | 'month') that a notice's web address or file name carries, e.g. /2026/06/ or 27052026."""
    if not url:
        return None
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    lo, hi = dt.date(2015, 1, 1), seen_on + dt.timedelta(days=3)
    name = path.rsplit("/", 1)[-1]
    for part in (name, path):
        for rx in URL_DAY:
            for m in rx.finditer(part):
                g = m.groupdict()
                try:
                    mo = int(g["m"]) if g.get("m") else MONTHS[g["mn"][:3].lower()]
                    d = dt.date(int(g["y"]), mo, int(g["d"]))
                except Exception:  # noqa: BLE001
                    continue
                if lo <= d <= hi:
                    return d, "day"
    for m in EPOCH.finditer(name):
        try:
            d = dt.datetime.fromtimestamp(int(m.group(1)), dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
        except Exception:  # noqa: BLE001
            continue
        if lo <= d <= hi:
            return d, "day"
    for rx in URL_MONTH:
        for m in rx.finditer(path):
            g = m.groupdict()
            try:
                mo = int(g["m"]) if g.get("m") else MONTHS[g["mn"][:3].lower()]
                d = dt.date(int(g["y"]), mo, 1)
            except Exception:  # noqa: BLE001
                continue
            if lo <= d <= hi:
                return d, "month"
    return None


def list_dates(context, seen_on):
    """Dates written next to the link on the institution's page: a last date (after a 'last date'
    phrase, or any date after the day we first saw the link) and the date it was posted."""
    if not context:
        return {}
    t = norm_text(context)
    lo, hi = dt.date(2015, 1, 1), seen_on + dt.timedelta(days=400)
    out = {}
    last = dates_after(t, LASTDATE_STRONG, lo, hi, 60)
    posted, later = [], []
    for d, a, _b in dates_in(t, lo, hi):
        if LASTDATE_STRONG.search(t[max(0, a - 60): a]):
            continue
        (later if d > seen_on + dt.timedelta(days=1) else posted).append(d)
    if last or later:
        out["cLast"] = max(last + later).isoformat()
    if posted:
        out["cDate"] = min(posted).isoformat()
    return out


def http_date(value):
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(value).date().isoformat()
    except Exception:  # noqa: BLE001
        return ""


def refresh_dates(item, today):
    """Combine every date clue into the dates the website shows:
    lastDate (last date to apply, or the walk-in date), interview, noticeDate (when the notice was issued)."""
    seen_on = dt.date.fromisoformat(item.get("firstSeen") or today)
    title = item.get("title", "")
    for k in ("lastDateFrom", "lastDateEst", "noticeDate", "noticeDatePrec", "noticeDateFrom", "interview"):
        item.pop(k, None)
    tt = text_dates(title, seen_on)                       # dates in the title
    cl = list_dates(item.get("context", ""), seen_on)     # dates next to the link on the page
    # readings before v5 kept only the final last date and the first 320 characters of the text
    if not item.get("v5") and item.get("excerpt"):
        for k, v in text_dates(item["excerpt"], seen_on).items():
            if k in ("tDated", "tFirst", "rolling"):
                item.setdefault(k, v)
    # -- when the notice was issued, best clue first
    cands = []
    if item.get("tDated"):
        cands.append((item["tDated"], "day", "notice"))
    if tt.get("tDated"):
        cands.append((tt["tDated"], "day", "title"))
    url_clues = [url_dates(u, seen_on) for u in (item.get("docUrl"), item.get("url"))]
    cands += [(ud[0].isoformat(), "day", "file") for ud in url_clues if ud and ud[1] == "day"]
    if cl.get("cDate"):
        cands.append((cl["cDate"], "day", "list"))
    if item.get("tFirst"):
        cands.append((item["tFirst"], "day", "notice"))
    if item.get("pdfDate"):
        cands.append((item["pdfDate"], "day", "pdf"))
    cands += [(ud[0].isoformat(), "month", "file") for ud in url_clues if ud and ud[1] == "month"]
    if item.get("httpDate"):
        cands.append((item["httpDate"], "day", "web"))
    hi = (seen_on + dt.timedelta(days=3)).isoformat()
    cands = [c for c in cands if "2015-01-01" <= c[0] <= hi]
    if cands:
        item["noticeDate"], item["noticeDatePrec"], item["noticeDateFrom"] = cands[0]
    nd = item.get("noticeDate", "")
    # -- last date to apply / walk-in date
    lasts = [(v, frm) for v, frm in ((item.get("tLast"), "notice"), (tt.get("tLast"), "title"),
                                     (cl.get("cLast"), "list"), (item.get("oldLast"), "notice")) if v]
    intv = [v for v in (item.get("tIntv"), tt.get("tIntv")) if v]
    floor = (dt.date.fromisoformat(nd) - dt.timedelta(days=2)).isoformat() if nd and item.get("noticeDatePrec") == "day" else ""
    lasts = [x for x in lasts if not floor or x[0] >= floor]
    intv = [v for v in intv if not floor or v >= floor]
    if intv:
        item["interview"] = max(intv)
    walkin = bool(WALKIN.search(title) or item.get("walkin"))
    if lasts:
        item["lastDate"], item["lastDateFrom"] = max(lasts)
    elif item.get("interview") and walkin:
        item["lastDate"], item["lastDateFrom"] = item["interview"], "interview"
    else:
        within = item.get("tWithin") or tt.get("tWithin")
        if within and nd:
            item["lastDate"] = (dt.date.fromisoformat(nd) + dt.timedelta(days=within)).isoformat()
            item["lastDateFrom"], item["lastDateEst"] = "within", within
        else:
            item["lastDate"] = ""
    if tt.get("rolling") or ROLLING.search(title):
        item["rolling"] = True
    item.pop("titleLastDate", None)
    return item


# ---------------------------------------------------------------- facts from the notice
ADVT_NO = re.compile(r"\b(?:advt\.?|advertisement|notification|employment\s+notice)\s*(?:no\.?|number|#)\s*[:.\-–]?\s*"
                     r"(?P<no>[A-Za-z0-9][A-Za-z0-9/\-–.&()_]{0,38})", re.I)
PAY_LEVEL = re.compile(r"\b(?:academic\s+|pay\s+)?level\s*[-–:]?\s*(?P<lv>1[0-4]A?)\b", re.I)
PAY_AMOUNT = re.compile(r"(?:rs\.?|₹|inr)\s*(?P<amt>[1-9][\d,]{2,8})\s*(?:/-)?\s*(?:\(?\s*(?:fixed|consolidated)\s*\)?\s*)?"
                        r"(?:per|/|p\.?)\s*(?P<per>lecture|month|class|period|hour|day|session)", re.I)
N_POSTS_TOTAL = re.compile(r"total\s+(?:no\.?\s+of\s+)?(?:posts?|vacanc\w*)\s*[:\-–=]?\s*(?P<n>\d{1,3})\b", re.I)
N_POSTS_TITLE = re.compile(r"\b(?P<n>\d{1,3})\s*(?:nos?\b\.?|posts?\b|vacanc(?:y|ies)\b|positions?\b)", re.I)
APPLY_ONLINE = re.compile(r"apply\s+online|online\s+(application|mode|portal|registration)|curec\.samarth|samarth\s+portal|"
                          r"through\s+(the\s+)?(online|web)\s*(portal|link)", re.I)
APPLY_POST = re.compile(r"speed\s+post|registered\s+post|by\s+post|hard\s+copy|in\s+person\s+(at|to)|by\s+hand", re.I)
APPLY_MAIL = re.compile(r"(e-?mail(ed)?|send)\s+(it\s+|the\s+application\s+|your\s+application\s+)?(to|at|on)\s+[\w.\-]+@[\w.\-]+", re.I)
URL_IN_TEXT = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
APPLY_URL_WORDS = re.compile(r"recruit|career|apply|samarth|curec|jobs?|online|forms|vacanc|rectt", re.I)
CATEGORY = re.compile(r"\b(UR|GEN|EWS|OBC|SC|ST|PwBD|PwD|BC-?A|BC-?B|DSC|OSC|ESM|SBC|MBC)\b")


def facts_from(text, title):
    t = norm_text(f"{title} {text}")
    out = {}
    m = ADVT_NO.search(t)
    if m:
        no = m.group("no").strip(".,;:-–()")
        if re.search(r"\d", no) and len(no) >= 2:
            out["advt"] = no
    levels = []
    for m in PAY_LEVEL.finditer(t):
        lv = "Level " + m.group("lv").upper()
        if lv not in levels:
            levels.append(lv)
    if levels:
        out["pay"] = ", ".join(levels[:3])
    else:
        amts = []
        for m in PAY_AMOUNT.finditer(t):
            a = f"₹{m.group('amt').rstrip(',')} per {m.group('per').lower()}"
            if a not in amts:
                amts.append(a)
        if amts:
            out["pay"] = ", ".join(amts[:2])
    m = N_POSTS_TITLE.search(norm_text(title)) or N_POSTS_TOTAL.search(t)
    if m and 1 <= int(m.group("n")) <= 999:
        out["nPosts"] = int(m.group("n"))
    how = []
    if WALKIN.search(t):
        how.append("Walk-in interview")
    if APPLY_ONLINE.search(t):
        how.append("Online")
    if APPLY_POST.search(t):
        how.append("By post / hard copy")
    if APPLY_MAIL.search(t):
        how.append("By email")
    if how:
        out["apply"] = how
    for u in URL_IN_TEXT.findall(text or ""):
        u = u.rstrip(".,;:")
        if APPLY_URL_WORDS.search(u) and len(u) < 200:
            out["applyUrl"] = u
            break
    cats = []
    for c in CATEGORY.findall(text or ""):
        c = c.replace("BCA", "BC-A").replace("BCB", "BC-B")
        if c not in cats:
            cats.append(c)
    if len(cats) >= 2:
        out["categories"] = cats[:10]
    return out


def tag(text, title):
    blob = f"{title}\n{text}"
    clean = NOT_SUBJECT.sub(" ", blob)
    posts = [name for name, rx in POSTS if rx.search(blob)]
    basis = [name for name, rx in BASIS if rx.search(blob)]
    subjects = []
    for name, rx, strict in SUBJECT_RX:
        if rx.search(clean):
            subjects.append(name)
    return posts, basis, subjects


TEXT_KEYS = ("tLast", "tIntv", "tWithin", "tDated", "tFirst", "rolling", "pdfDate", "httpDate", "facts", "oldLast", "walkin")


def analyse(item, allow_ocr, today):
    item.pop("readError", None)
    try:
        doc = read_notice(item["url"], allow_ocr, item.get("title", ""))
    except Exception as e:  # noqa: BLE001
        item["readError"] = f"{type(e).__name__}: {str(e)[:100]}"
        if item.get("analysed") and item.get("docKind") not in (None, "unreadable"):
            # The site didn't answer today: keep what an earlier reading found, and work out the dates again.
            if not item.get("v5") and item.get("lastDate"):
                item["oldLast"] = item["lastDate"]
            item["analysisVersion"] = ANALYSIS_VERSION
            refresh_dates(item, today)
            return item
        doc = {"text": "", "kind": "unreadable", "ocr": False, "pdf_url": "", "pdfDate": "", "httpDate": ""}
    text, kind = doc["text"], doc["kind"]
    seen_on = dt.date.fromisoformat(item.get("firstSeen") or today)
    title = item["title"]
    is_pdf = kind in ("pdf", "html+pdf")
    for k in TEXT_KEYS:
        item.pop(k, None)
    if is_pdf:
        # The PDF is the notice itself: read posts, subjects, dates and facts from its text.
        posts, basis, subjects = tag(text, title)
        if len(subjects) > 30:
            # Lists nearly every subject: a general notice or a prospectus. Trust the title only.
            subjects = tag("", title)[2]
        item.update(text_dates(text, seen_on))
        facts = facts_from(text, title)
    else:
        # A web page carries menus and other notices too: trust its title, plus the text right around it.
        posts, basis, subjects = tag("", title)
        part = near_title(text, title) if kind == "html" else ""
        if part:
            td = text_dates(part, seen_on)
            item.update({k: v for k, v in td.items() if k in ("tLast", "tIntv", "tWithin", "tDated", "rolling")})
        facts = facts_from("", title)
    if WALKIN.search(title) or (is_pdf and WALKIN.search(" ".join(text[:3000].split()))):
        item["walkin"] = True
    if facts:
        item["facts"] = facts
    item.update({
        "analysed": True,
        "analysisVersion": ANALYSIS_VERSION,
        "v5": True,
        "docKind": kind,
        "docUrl": doc["pdf_url"] if kind == "html+pdf" else "",
        "ocr": doc["ocr"],
        "textRead": is_pdf and len(text.strip()) > 150,
        "posts": posts,
        "basis": basis,
        "subjects": subjects,
        "stage": stage_of(title, text if is_pdf else ""),
        "excerpt": " ".join(text.split())[:320] if is_pdf else "",
        "yearHint": year_hint(title, urllib.parse.unquote(item["url"]), text[:3000] if is_pdf else "") or item.get("yearHint"),
    })
    if doc.get("pdfDate"):
        item["pdfDate"] = doc["pdfDate"]
    if doc.get("httpDate"):
        item["httpDate"] = doc["httpDate"]
    refresh_dates(item, today)
    return item


def push_file(path, repo_path, message):
    """Upload a file to the repository's main branch through the GitHub API (no git needed)."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("--push needs GITHUB_TOKEN and GITHUB_REPOSITORY; not uploading")
        return False
    api = f"https://api.github.com/repos/{repo}/contents/{repo_path}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    content = base64.b64encode(open(path, "rb").read()).decode()
    for attempt in range(5):
        r = requests.get(api, headers=headers, params={"ref": "main"}, timeout=60)
        body = {"message": message, "content": content, "branch": "main"}
        if r.status_code == 200:
            body["sha"] = r.json().get("sha")
        r = requests.put(api, headers=headers, json=body, timeout=180)
        if r.status_code in (200, 201):
            print(f"Uploaded {repo_path} ({len(content) * 3 // 4 // 1024} KB)")
            return True
        print(f"Upload attempt {attempt + 1} failed: {r.status_code} {r.text[:200]}")
        time.sleep(5 + 5 * attempt)
    return False


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Daily faculty-notice checker")
    ap.add_argument("--group", choices=["main", "india", "all"], default="all",
                    help="main: sources reachable from GitHub; india: sources that need a computer in India")
    ap.add_argument("--push", action="store_true", help="upload the result through the GitHub API")
    args = ap.parse_args()
    out_name = GROUP_FILES[args.group]
    out_path = os.path.join(HERE, out_name)

    all_sources = json.load(open(SOURCES_FILE, encoding="utf-8"))["sources"]
    # Entries with "check": false (or no page to read) are listed on the website only.
    all_sources = [s for s in all_sources if s.get("check", True) and s.get("url")]
    if args.group == "main":
        sources = [s for s in all_sources if s.get("runOn") != "india"]
    elif args.group == "india":
        # The India-only sources, plus any GitHub source that failed in GitHub's last run.
        failed_main = set()
        try:
            main_health = json.load(open(os.path.join(HERE, "notices.json"), encoding="utf-8")).get("health", [])
            failed_main = {h["name"] for h in main_health if not h.get("ok")}
        except Exception:  # noqa: BLE001
            pass
        sources = [s for s in all_sources if s.get("runOn") == "india" or s["name"] in failed_main]
    else:
        sources = all_sources
    group_names = {s["name"] for s in sources}

    try:
        old = json.load(open(out_path, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        old = {"items": [], "health": []}
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    now = dt.datetime.now(ist)
    today = now.date().isoformat()
    items = {it["id"]: it for it in old.get("items", [])}
    checked_before = {h["name"] for h in old.get("health", []) if h.get("ok")} | set(old.get("everRead", []))
    # Pages read before: a notice found on a page read for the first time (a new or corrected address)
    # was already there, so it is not counted as new. The first run with this rule learns the pages.
    learn_pages = "everPages" not in old
    ever_pages = set(old.get("everPages", [])) | {it.get("page") for it in items.values() if it.get("page")}

    with cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = list(ex.map(scan_source, sources))
    print(f"[{args.group}] Scanned {len(results)} sources in {time.time() - START:.0f}s")

    new_count = 0
    for res in results:
        first_time = res["name"] not in checked_before
        for f in res["found"]:
            if f["id"] in items:
                it = items[f["id"]]
                it["lastSeen"] = today
                it["url"] = f["url"]
                it.update({"source": res["name"], "state": res["state"], "type": res["type"], "district": res["district"]})
                if f.get("context"):
                    it["context"] = f["context"]
                if not it.get("analysed"):
                    it["yearHint"] = f.get("yearHint")
            else:
                new_page = not learn_pages and f.get("page") not in ever_pages
                items[f["id"]] = {**f, "source": res["name"], "state": res["state"], "type": res["type"],
                                  "district": res["district"],
                                  "firstSeen": today, "lastSeen": today, "baseline": first_time or new_page}
                if not (first_time or new_page):
                    new_count += 1
    for res in results:
        ever_pages.update(res.get("pagesRead", []))

    # Work out every notice's dates again from all its clues (title, address, list, text).
    for it in items.values():
        if not it.get("v5") and it.get("lastDate") and it.get("analysed"):
            it.setdefault("oldLast", it["lastDate"])
        if it.get("analysisVersion") != ANALYSIS_VERSION:
            it["stage"] = stage_of(it.get("title", ""))     # until a notice is read, judge it by its title
        refresh_dates(it, today)

    # Read notices that haven't been read yet: new ones first, then the rest.
    todo = [it for it in items.values()
            if it.get("source") in group_names and it.get("lastSeen") == today
            and (not it.get("analysed") or it.get("analysisVersion") != ANALYSIS_VERSION)]
    todo.sort(key=lambda it: it.get("firstSeen", ""), reverse=True)   # newest first
    todo.sort(key=lambda it: it.get("baseline", False))                # then new before baseline
    todo = todo[:ANALYSE_PER_RUN]

    def work(it):
        if time.time() - START > TIME_BUDGET:
            return False
        analyse(it, False, today)
        return True

    # First pass without OCR (fast, in parallel); then OCR for scanned PDFs.
    with cf.ThreadPoolExecutor(max_workers=READ_WORKERS) as ex:
        analysed = sum(1 for done in ex.map(work, todo) if done)
    print(f"Read {analysed} notices by {time.time() - START:.0f}s")
    if can_ocr():
        scanned = [it for it in todo if it.get("analysisVersion") == ANALYSIS_VERSION
                   and it.get("docKind") in ("pdf", "html+pdf") and not it.get("textRead")][:OCR_PER_RUN]

        def ocr_work(it):
            if time.time() - START > TIME_BUDGET:
                return False
            analyse(it, True, today)
            return True
        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            n_ocr = sum(1 for done in ex.map(ocr_work, scanned) if done)
        print(f"OCR on {n_ocr} scanned PDFs by {time.time() - START:.0f}s")

    cutoff = (now.date() - dt.timedelta(days=KEEP_DAYS)).isoformat()
    kept = [it for it in items.values()
            if it.get("source") in group_names and it.get("lastSeen", today) >= cutoff
            and (it.get("verifiedRule") or is_notice(it.get("title", "")))]
    kept.sort(key=lambda it: (it.get("firstSeen", ""), it.get("source", "")), reverse=True)

    via = "india" if args.group == "india" else "github"
    health = [{**{k: r[k] for k in ("name", "state", "type", "district", "url", "ok", "error", "pagesChecked", "matches")}, "via": via}
              for r in results]
    if args.group == "main":
        # List the India-only sources too, so the site's table shows every source.
        health += [{"name": s["name"], "state": s["state"], "type": s.get("type", ""), "district": s.get("district", ""),
                    "url": s["url"], "ok": False,
                    "error": "Waiting for the check from India (this site blocks servers outside India).",
                    "pagesChecked": 0, "matches": 0, "via": "india", "pending": True}
                   for s in all_sources if s.get("runOn") == "india"]
    ever = sorted(checked_before | {r["name"] for r in results if r["ok"]})
    out = {
        "group": args.group,
        "checkedAt": now.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
        "checkedDate": today,
        "sourcesOk": sum(1 for r in results if r["ok"]),
        "sourcesTotal": len(health),
        "newToday": new_count,
        "analysedToday": analysed,
        "waitingToBeRead": sum(1 for it in kept if it.get("lastSeen") == today and
                               (not it.get("analysed") or it.get("analysisVersion") != ANALYSIS_VERSION)),
        "everRead": ever,
        "everPages": sorted(p for p in ever_pages if p)[:20000],
        "subjectNames": [n for n, _, _ in SUBJECTS],
        "postNames": [n for n, _ in POSTS],
        "items": kept,
        "health": health,
    }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, separators=(",", ":"))
    print(f"[{args.group}] {out['sourcesOk']}/{out['sourcesTotal']} sources OK; {new_count} new notices; "
          f"{analysed} read; {out['waitingToBeRead']} waiting; {len(kept)} tracked; {time.time() - START:.0f}s")
    for r in results:
        if not r["ok"]:
            print(f"  [ERR] {r['name']}: {r['error']}")
    if args.push:
        if not push_file(out_path, out_name, f"{args.group} check {today}"):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
