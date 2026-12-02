#!/usr/bin/env python3
"""A synthetic REDCap project, records and probes, used to make golden vectors with REDCap itself (committable: nothing real).

  synth_project.py build   writes fixtures/synthetic.xml (the ODM REDCap imports) and out/synth_spec.json (records + probes)
  synth_project.py merge   joins out/synth_oracle.json (REDCap's answers, from probe.php) with the spec into python/tests/redcap_vectors.json

Flow:  python3 php-oracle/synth_project.py build
       ./php-oracle/run.sh probe.php /src_fixtures/synthetic.xml      (see README)
       python3 php-oracle/synth_project.py merge
"""
import json
import os
import sys
from xml.sax.saxutils import quoteattr

from variants import VARIANTS, variant_in

here = os.path.dirname(os.path.abspath(__file__))
TODAY = "2024-02-29"

# --- project ----------------------------------------------------------------------------------------------------------------

EVENTS = [  # (unique name, label, arm number, arm name, repeating, forms)
    ("baseline_arm_1", "Baseline", "1", "Arm 1", False, ["demo", "pr", "rep"]),
    ("followup_arm_1", "Followup", "1", "Arm 1", False, ["demo", "pr"]),
    ("visit_arm_1", "Visit", "1", "Arm 1", True, ["vis"]),
    ("enrol_arm_2", "Enrol", "2", "Arm 2", False, ["demo", "pr"]),
]
REPEATING_INSTRUMENTS = [("rep", "baseline_arm_1")]

DEMO = [  # (variable, field type, validation, choices)
    ("record_id", "text", "", None),
    ("a", "text", "number", None),
    ("b", "text", "number", None),
    ("s", "text", "", None),
    ("n", "text", "number", None),
    ("blank", "text", "", None),
    ("dymd", "text", "date_ymd", None),
    ("ddmy", "text", "date_dmy", None),
    ("dmdy", "text", "date_mdy", None),
    ("dt", "text", "datetime_ymd", None),
    ("cb", "checkbox", "", ["1", "2", "3"]),
    ("yn", "yesno", "", None),
    ("dd", "dropdown", "", ["1", "2", "3"]),
    ("nc", "text", "number_comma_decimal", None),
    ("t1", "text", "time", None),
    ("t2", "text", "time", None),
    ("hgt", "text", "number", None),
    ("wgt", "text", "number", None),
    ("u1", "text", "", None),   # non-ASCII text (record r6)
    ("u2", "text", "", None),
    ("u3", "text", "", None),
    ("u4", "text", "", None),
    ("u5", "text", "", None),
    ("w1", "text", "", None),   # number-like text (record r6, fourth round)
    ("w2", "text", "", None),
    ("w3", "text", "", None),
    ("w4", "text", "", None),
    ("w5", "text", "", None),
]
REP = [("rv", "text", "", None), ("rn", "text", "number", None), ("rcb", "checkbox", "", ["1", "2", "3"])]
VIS = [("vv", "text", "", None), ("vn", "text", "number", None)]
FORMS = ["demo", "pr", "rep", "vis"]
FORM_DEFINITIONS = [("demo", DEMO), ("rep", REP), ("vis", VIS)]   # forms with fixed fields; "pr" holds the probes
CLASSIC = False   # set by `build classic` / `merge classic`: the second, classic (no events) project further down
CROSS = False     # set by `build crossevent` / `merge crossevent`: the fourth, longitudinal project whose repeating form is used in two events (very small)
NOREPEAT = False  # set by `build norepeat` / `merge norepeat`: the third, longitudinal project with nothing repeating (very small)

# --- probes -----------------------------------------------------------------------------------------------------------------

EXPRESSIONS = """
[a] + [b]|[a] - [b]|[a] * [b]|[a] / [b]|[b] / [a]|[a] / [blank]|[a] + [blank]|[a] ^ 2|[n] * 2|-[a]|[a] + '3'|[a] + [s]
round([n])|round([n], 1)|round([blank])|round([a] / [b], 1)|roundup([n])|roundup([n], 1)|rounddown([n])|abs([n])|abs([blank])|sqrt([a])|sqrt([n])|sqrt(-1)
min([a],[b])|max([a],[b],[n])|min([blank],[a])|mean([a],[b],[n])|sum([a],[b],[blank])|mean([blank])|median([a],[b],[n])|stdev([a],[b],[n])|sum([a],[s])
[a] = 5|[a] = '5.0'|[a] > [b]|[s] = 'abc'|[s] = 'ABC'|[s] < 'b'|[blank] = ''|[blank] = 0|[blank] < 1|[blank] > -1|[a] <> ''|[b] = 0|[blank] <> 5|[s] > [a]|[n] >= 3.5|'10' < '9'|10 < 9|[a] = [b]|'abc' < 'abd'|[blank] = [blank]|[a] = '05'
([a]) = ''|[a] + [blank] = ''|if([a] > 9, '', 'x') = ''|'' = [a] + [b]|[rv][1] = ''|[a] = '' and [b] = ''|[a] <> '' or [b] = ''|datediff([dymd], 'today', 'd') = ''|left([s], 2) = ''|round([a], 1) = ''|min([a], [b]) = ''
ismissingcode([a])|ismissingcode([s])|isblankormissingcode([s])|isblankormissingcode([blank])|hasmissingcode([a], 'NA,NI')|hasmissingcode([a], 'NI')|isblanknotmissingcode([a])|[a] = 'NA'|[a] + 1 = 6|[dd] = 2|[dd] < 3|[dd] = 'NA'|[yn] = 1|[yn] = 'NA'|datediff([dymd], 'today', 'd') = 19|isnumber([a])|[s] = 'NI'|[a] = ''|[dd] = ''|[dd] > 1
[nc] + 1 = 4.5|[nc] = 3.5|[nc] > 3|round([nc], 1) = 3.5|[nc] = ''|[nc] <> [a]|sum([nc], [a]) = 8.5|isnumber([nc])
[a] = 5 = 1|[a] = 5 or [b] = 0 = 1|([a] = 5 or [b] = 0 = 1) and [s] = 'abc'|[a] < 9 < 10|[a] < 9 = 1|1 = 1 = 1|[a] = 5 and [b] = 0 = 1|([a] = 5) = 1|[a] > 1 = [b]|[a] <> [b]|[a] != [b]|[b] <> [a]|[a] <= [b]|[a] >= [b]|[b] <= [a]|[b] >= [a]|[b] < [a]|[b] > [a]|[a] = 5 and [b] = 0|[a] = 5 or [blank] = 1|not([a] = 5)|[a] = 5 and ([b] = 1 or [blank] = '')|([a] = 5 or [b] = '1') and [s] = 'abc'|[a] = 5 or [b] = 1 and [s] = 'zzz'|[a] = 6 or [b] = '1' and [s] = 'abc'|[b] = 0 or [a] = 9 and [s] = 'q'
if([a] > 3, 1, 0)|if([blank], 1, 2)|if([a] / [blank] > 1, 1, 2)|if([a] > 3, 'big', 'small')|if([a] = '', 'x', [a])|if(1, [a] / [blank], 3)|[yn] = 1|[dd] = 2|[cb(1)] = 1|[cb(2)] = '0'|[cb(1)] = '1' and [cb(3)] = '1'|[cb(9)] = '1'|[cb(1)] + [cb(3)]
contains([s], 'b')|contains('abc', [blank])|not_contain([s], 'b')|starts_with([s], 'ab')|ends_with([s], 'bc')|length([s])|length([blank])|left([s], 2)|right([s], 2)|mid([s], 2, 1)|concat([a], '-', [b])|concat([s], [blank])
lower([s])|upper([s])|trim([s])|trim([s]) = 'padded'|concat([s], [blank]) = 'abc'|isnumber([a])|isinteger([n])|isnumber([blank])|isnumber('abc')|[s] = ''|isblankormissingcode([blank])|isblankormissingcode([a])
trim(concat(left([s], 2), right([s], 1)))|concat([a], [b])|if([a] > 3, [s], [a])
datediff([dymd], '2024-03-10', 'd')|datediff([dymd], [ddmy], 'd')|datediff([dymd], '2024-03-10', 'd', 'dmy')|datediff('10-03-2024', '10-02-2024', 'd', 'dmy')|datediff('02-10-2024', '03-10-2024', 'd', 'mdy')
datediff([dymd], 'today', 'd')|datediff('today', [dymd], 'y', true)|datediff([dymd], '2025-02-10', 'y')|datediff([dymd], '2025-02-10', 'M')|datediff([dt], '2024-02-11 16:45', 'h')|datediff([dt], '2024-02-11 16:45', 'm', true)
datediff([dt], '2024-02-11 16:45', 's')|datediff([blank], 'today', 'd')|datediff([dymd], '2024-13-45', 'd')|datediff([dymd], '2024-03-10', 'd') > 20|datediff([dymd], '2024-03-10', 'd', 'mdy')|datediff([dmdy], [ddmy], 'd', 'mdy')|datediff([dymd], '2024-03-10', 'x')
[dymd] = '2024-02-10'|[dymd] < [dt]|[dt] = '2024-02-10 14:30'|[ddmy] > '2024-01-01'|'today' = [dymd]
!([a] = 5)|([a])^(2) = 25|([a])^(2)|-5 + [a]|[a] != 5|[a] == 5|[a] && [b]|[a] AND [b]|[a] OR [b]|[a] <> '5'|-([a])|!([a] = 5) and [b] = 0
year([dymd]) = 2024|month([dymd]) = 2|day([dymd]) = 10|mod(7, 3) = 1|mod([a], 3) = 2|exponential(0) = 1|log(1) = 0|pow(2, 3) = 8|find('b', 'abc') = 2|replace_text('abc', 'b', 'x') = 'axc'|concat_ws('-', [a], [blank], [b]) = '5-0'
dayoftheweek([dymd]) = 'saturday'|isblanknotmissingcode([blank])|ismissingcode([a])|[a] > '' |[blank] > ''|[blank] < ''|[a] < ''|[s] <> ''|'abc' = [s]|[a] = '5' and [s] = 'abc'|if([a] = 5, [b], [s])|round(2.5)|round(-2.5)|round(1.005, 2)|round(2.675, 2)|[a] = 5.0|1/3 = 0.3333333333333333|0.1 + 0.2 = 0.3|if(datediff([dymd], 'today', 'd') > 10, 'old', 'new')|round(datediff([dymd], 'today', 'y', true), 1)|rounddown(datediff([dymd], '2025-02-10', 'y', true))
""".replace("\n", "|").split("|")
EXPRESSIONS = [item.strip() for item in EXPRESSIONS if item.strip()]

_NEW_EXPRESSIONS = """
log([a],1)|log(10,1)|log(0)|log(-1)|log([a],0)|log([blank])|log([a])|exponential(1000)|exponential(710)|exponential(-1000)|exponential([a])|round([n],30)|round(123456789,20)|round([n],-400)|roundup([n],30)|roundup([n],-400)|rounddown([n],30)|rounddown([n],-400)|round(1234.5678,-2)|round(5,2)
([a])^(1000)|([a])^(-1)|(0)^(-1)|([blank])^(-1)|(10)^(400)|([a])^(0.5)|(-8)^(0.5)|pow([a])|pow(10,400)|pow([a],0.5)|mod([a],0)|sqrt([blank])|abs(-[a])
log([a],1) > 0|log(0) = 1|exponential(1000) > 1|([a])^(1000) > 1|round([n],30) = 3.5|pow(10,400) > 1|log(-1) = 1|log([a],0) > 0
datediff('8:30am','9:30am','h')|datediff([s],'8:30am','h')|datediff('8:30am','10:00','m')|datediff('08:30','8:30am','h')|datediff('8:30am','8:30am','h') = 0|'8:30am' < '9:00'|[dt] < '8:30am'
if([a]=1,1,if([a]=2,2,if([a]=3,3,if([a]=4,4,if([a]=5,5,0)))))|if([a]=1,1,if([a]=2,2,if([a]=3,3,if([a]=4,4,if([a]=5,5,0))))) > 1
log(1000,10)|log(100,10)|log(8,2)|log(1000000000000000,10)|log([a]*200,10)|log(1000,10) = 3|log(100,10) = 2|log(8,2) = 3|log(1000000000000000,10) = 15|log([a]*200,10) = 3|log(1000,10) >= 3|log(1000)|log(1000) = 6.907755278982137|rounddown(log(1000,10))|rounddown(log([a]*200,10)) = 3|log(1000,10) <> 3|log(0.001,10)|log(1,10)|log(2,2)|log(1024,2)|log(10,10)|log(1000,10) - 3|log(9,3)|log(125,5)|log(1000,10) < 3|log(1000,10) > 2.99999
true|false|if([a]=1,true,false)|if([a]=5,true,false)|[a] = true|[a] = false|true = 1|false = 0|true = 'true'|[s] = true|[blank] = false|[blank] = true|true and [a] = 5|false or [a] = 5|true and false|true or false|true + 1|false + 1|if([a]=5,true,false) = 1|if([a]=5,true,false) = true|if([a]=1,true,false) = false|if([a]=1,true,false) = 0|if([a]=1,true,false) = ''|concat(true,'x')|concat(false,'x')|if(true,1,2)|if(false,1,2)|[a] = 5 = true|true = true|true > false|if([a]=1,true,false) + 1
[demo_complete]|[demo_complete] = 0|[demo_complete] = ''|[demo_complete] = '0'|[demo_complete] <> ''|[demo_complete] + 1|[demo_complete] + 1 = 1|[demo_complete] < 2|[demo_complete] > -1|[demo_complete] = 1|[demo_complete] * 2|[a] + [demo_complete]|if([demo_complete] = '', 'blank', 'x')|[pr_complete] = 2|[pr_complete] = ''|[pr_complete] < 2|[pr_complete] + 1|[rep_complete] = 0|[rep_complete] = ''|isnumber([demo_complete])|[demo_complete] = [blank]|[demo_complete] > ''|[demo_complete] < ''|if([demo_complete], 'y', 'n')|sum([demo_complete], 1)|round([demo_complete] / 2)|[demo_complete] = 2|min([demo_complete],[a])
datediff([dt],[dymd],'d')|datediff([dt],[dymd],'h')|datediff([dymd],[dt],'h')|datediff([dt],'2024-02-10','h')|datediff([dt],'2024-02-10 ','h')|datediff([blank],[dt],'h')|datediff([dt],[blank],'h')|datediff([dt],'2024-02-10 14:30','m')|datediff([dt],'2024-02-10 14:30:15','s')|datediff([t1],[t2],'h')|datediff([t1],[t2],'h') > 4|datediff([t1],'10:30','h')|datediff([t1],'10:30','m')|datediff('08:00','10:30','m')|datediff('08:00','10:30','h')|datediff([t2],[t1],'h')|datediff([t1],[t1],'h')|datediff([t1],[t2],'s')
datediff('2024-01-01 ','2024-01-05','d')|datediff('2024-01-01 10:00','2024-01-05 12:30','d')|datediff('2024-01-01 10:00','2024-01-05 12:30','h')|datediff('2024-01-01 10:00','2024-01-05 12:30','m')|datediff('2024-01-01 10:00','2024-01-05 12:30','s')|datediff('2024-01-01 10:00','2024-01-05 12:30','y')|datediff('2024-01-01 10:00','2024-01-05 12:30','M')|datediff('2024-01-01 ','2024-01-05 12:30','h')|datediff('2024-01-01 10:00:30','2024-01-05','s')
datediff('2024-01-01 10:00','2024-01-05 12:30','d','ymd')|datediff('2024-01-01 10:00','2024-01-05 12:30','h','ymd')|datediff('2024-01-01 ','2024-01-05','d','ymd')|datediff('01-01-2024 10:00','05-01-2024 12:30','d','dmy')|datediff('01-01-2024 10:00','05-01-2024 12:30','h','dmy')|datediff('01-01-2024 ','05-01-2024','d','dmy')|datediff('01-01-2024 10:00','01-05-2024 12:30','d','mdy')|datediff('01-01-2024 10:00','01-05-2024 12:30','h','mdy')|datediff('01-01-2024 ','01-05-2024','d','mdy')|datediff('2024-01-01 10:00','2024-01-05 12:30','h','dmy')|datediff('2024-01-01 10:00','2024-01-05 12:30','h','mdy')|datediff('2024-01-01 10:00','2024-01-05 12:30','m','ymd',true)|datediff('01-01-2024 10:00','05-01-2024 12:30','m','dmy',true)|datediff('01-01-2024 10:00','01-05-2024 12:30','m','mdy',true)|datediff('2024-01-01 ','2024-01-05','h','ymd')|datediff('01-01-2024 ','05-01-2024','h','dmy')|datediff('01-01-2024 ','01-05-2024','h','mdy')
datediff([ddmy],'10-03-2024','d')|datediff('10-03-2024',[ddmy],'d')|datediff([dmdy],'03-10-2024','d')|datediff('03-10-2024',[dmdy],'d')|datediff([ddmy],'10-03-2024','d','dmy')|datediff([dmdy],'03-10-2024','d','mdy')|datediff([dymd],'2024-03-10 08:00','h')|datediff([dymd],'2024-03-10 ','d')|datediff([ddmy],'10-03-2024 08:00','h')|datediff([dmdy],'03-10-2024 08:00','h')
round(([a]*10)/(([n])^(2)),1)|([a])|(([a]))|round(([a]*10)/(([b]+1)^(2)),1)|([a]) + ([b])|(([a]) * 2)|([a]) * ([n])|([a])^(2) + ([n])
"""
EXPRESSIONS += [item.strip() for item in _NEW_EXPRESSIONS.replace("\n", "|").split("|") if item.strip()]


def _nested_if(depth):
    text = "0"
    for level in range(1, depth + 1):
        text = "if([a]=%d,%d,%s)" % (level, level, text)
    return text


EXPRESSIONS += ["round(([wgt]*10000)/(([hgt])^(2)),1)", "([hgt]) > 100", "(([hgt])) = 170", "([wgt]) + 1", "([hgt])^(2) > 1"]
EXPRESSIONS += [_nested_if(100), _nested_if(100) + " > 1", _nested_if(60), _nested_if(60) + " > 1", _nested_if(100) + " = 5", _nested_if(60) + " = 5"]

# --- open questions (second round): appended, so the ids of the probes above are unchanged ---------------------------------------
UNICODE_VALUES = {"u1": "\u00e9", "u2": "\u00c4Bc", "u3": "\u65e5\u672c", "u4": "\U0001F600a", "u5": "\u00a0\u00e9\u00a0"}   # e-acute, A-umlaut B c, "nihon", emoji a, NBSP e-acute NBSP
OPEN_EXPRESSIONS = []
OPEN_GROUPS = []   # (group name, index in OPEN_EXPRESSIONS where it starts): for reading the answers
OPEN_GROUPS.append(("1 -INF", len(OPEN_EXPRESSIONS)))
# 1. -INF
OPEN_EXPRESSIONS += ["-exponential(1000)", "(0-1)*exponential(1000)", "-exponential(1000) < 0", "exponential(1000)", "-exponential(1000) = -exponential(1000)", "exponential(1000) - exponential(1000)", "-exponential(1000) + 1", "round(-exponential(1000))", "abs(-exponential(1000))"]
OPEN_GROUPS.append(("2 number literals", len(OPEN_EXPRESSIONS)))
# 2. number literals
OPEN_EXPRESSIONS += ["010", "08", "0x10", "1e3", "1E3", ".5", "5.", "-0", "1_000", "010 = 10", "08 = 8", "0x10 = 16", "1e3 = 1000", "1E3 = 1000", ".5 = 0.5", "5. = 5", "-0 = 0", "1_000 = 1000", "010 + 1", "08 + 1", "1e3 + 1", "[a] = 05", "[a] = 5.0", "007", "00", "0.0", "1e", "1e+3", "1e-3", "0b11", "0o7", "1.5e3", "1.e3", "- 5", "+5", "++5", "1 2", "5..2"]
OPEN_GROUPS.append(("3 number formatting", len(OPEN_EXPRESSIONS)))
# 3. number formatting of results
OPEN_EXPRESSIONS += ["2.0", "4/2", "1/3", "0.1+0.2", "1e20", "1e-7", "1e15", "1e14", "123456789012345678", "0.00001", "100000000000000000000", "2/3", "10/4", "1e300*1e10", "-1/3", "3.10", "1234567.891", "0.1*3", "round(1/3,5)", "2^0.5", "(2)^(0.5)", "(10)^(15)", "(10)^(14)", "(10)^(-7)", "[n]*1e6", "[a]/3", "[n]/3"]
OPEN_EXPRESSIONS += ["concat(2.0,'x')", "concat(4/2,'x')", "concat(1e3,'')", "concat(1/3,'x')", "concat(0.1+0.2,'x')", "concat(1e20,'x')", "concat(1e-7,'x')", "concat([n],'x')", "concat([a]/3,'x')", "concat(5.0,'')", "concat(1e15,'')", "concat(-0,'')", "concat(1e3,'') = '1000'", "concat(4/2,'x') = '2x'", "concat(2.0,'x') = '2x'"]
OPEN_GROUPS.append(("4 non-ASCII strings", len(OPEN_EXPRESSIONS)))
# 4. string functions on non-ASCII text
for _variable in ("u1", "u2", "u3", "u4"):
    _x = "[%s]" % _variable
    OPEN_EXPRESSIONS += ["length(%s)" % _x, "left(%s,1)" % _x, "right(%s,1)" % _x, "mid(%s,2,1)" % _x, "mid(%s,1,2)" % _x, "find('a',%s)" % _x, "find('c',%s)" % _x, "find('B',%s)" % _x, "upper(%s)" % _x, "lower(%s)" % _x, "trim(%s)" % _x,
                         "contains(%s,'a')" % _x, "starts_with(%s,'A')" % _x, "ends_with(%s,'a')" % _x, "replace_text(%s,'a','z')" % _x, "concat(%s,'|')" % _x,
                         "length(%s) = 1" % _x, "length(%s) = 2" % _x, "left(%s,1) = mid(%s,1,1)" % (_x, _x)]
OPEN_EXPRESSIONS += ["upper([u1]) = '\u00c9'", "upper([u1]) = '\u00e9'", "lower([u1]) = '\u00e9'", "left([u1],1) = '\u00e9'", "[u1] = '\u00e9'", "contains([u1],'\u00c9')", "starts_with([u1],'\u00e9')", "replace_text([u1],'\u00e9','e') = 'e'", "find('\u00e9',[u1])",
                     "lower([u2]) = '\u00e4bc'", "lower([u2]) = '\u00c4bc'", "upper([u2]) = '\u00c4BC'", "left([u2],1) = '\u00c4'", "right([u2],2) = 'Bc'", "mid([u2],2,2) = 'Bc'", "length([u2]) = 4", "length([u2]) = 3", "find('B',[u2]) = 3", "find('B',[u2]) = 2",
                     "length([u3]) = 6", "length([u3]) = 2", "left([u3],1) = '\u65e5'", "right([u3],1) = '\u672c'", "mid([u3],2,1) = '\u672c'", "find('\u672c',[u3])", "contains([u3],'\u672c')",
                     "length([u4]) = 5", "length([u4]) = 2", "length([u4]) = 3", "left([u4],1) = '\U0001F600'", "right([u4],1) = 'a'", "mid([u4],2,1) = 'a'", "find('a',[u4]) = 5", "find('a',[u4]) = 2", "find('a',[u4]) = 3",
                     "length([u5])", "trim([u5])", "length(trim([u5]))", "trim([u5]) = '\u00e9'", "length(trim([u5])) = 2", "length([u5]) = 4", "length([u5]) = 2", "[u5] = ' \u00e9 '", "upper([u5])", "lower([u5])", "length([blank])", "length([u1] )"]
OPEN_GROUPS.append(("5 false/blank arguments", len(OPEN_EXPRESSIONS)))
# 5. false / blank / true / empty text arguments of the statistical functions
OPEN_EXPRESSIONS += ["min(1,false)", "max(false,2)", "mean(1,false,3)", "sum([blank],2)", "sum(false,2)", "sum(1,false)", "median(1,false,3)", "stdev(1,false,3,5)", "min(false,false)", "max(false,false)", "mean(false,false)", "sum(false,false)", "median(false,false)", "stdev(false,false)",
                     "min(1,true)", "max(1,true)", "sum(1,true)", "mean(1,true,3)", "median(1,true,3)", "stdev(1,true,3,5)", "min([blank],2)", "max([blank],2)", "mean([blank],2)", "median([blank],2,4)", "stdev([blank],2,4,6)", "min(1,'')", "max(-1,'')", "sum(1,'')", "mean(1,'',3)", "median(1,'',3)", "stdev(1,'',3,5)",
                     "min([n],false)", "max([n],false)", "mean([n],false)", "sum([n],false)", "min(1,'a')", "max(1,'a')", "sum(1,'a')", "mean(1,'a',3)", "median(1,'a',3)", "stdev(1,'a',3,5)", "min(false)", "max(false)", "mean(false)", "sum(false)", "median(false)", "stdev(false)", "min()", "sum()",
                     "min(1,false) = 0", "max(false,-2) = 0", "mean(1,false,3) = 2", "mean(1,false,3) = 1.3333333333333333", "sum([blank],2) = 2", "median(1,false,3) = 1", "stdev(1,false,3,5) = 2", "min(1,false) = 1", "max(false,-2) = -2", "sum(false,2) = 2"]
OPEN_GROUPS.append(("6 chkNull of event-qualified references", len(OPEN_EXPRESSIONS)))
# 6. chkNull wrapping of an event-qualified reference to a blank numeric field in another event (the pages of baseline and followup)
OPEN_EXPRESSIONS += ["[baseline_arm_1][a] = 0", "[baseline_arm_1][a] < 5", "[baseline_arm_1][a] + 1", "[baseline_arm_1][a] > -1", "[baseline_arm_1][a] = ''", "[baseline_arm_1][a] <> ''", "[baseline_arm_1][a] = [a]", "[baseline_arm_1][a] = [b]", "[baseline_arm_1][a] * 2", "round([baseline_arm_1][a])", "sum([baseline_arm_1][a],1)",
                     "[followup_arm_1][n] = 0", "[followup_arm_1][n] < 5", "[followup_arm_1][n] + 1", "[followup_arm_1][n] = ''", "[followup_arm_1][b] = 0", "[followup_arm_1][b] < 5", "[followup_arm_1][b] + 1", "[followup_arm_1][b] = ''",
                     "[enrol_arm_2][a] = 0", "[enrol_arm_2][a] < 5", "[enrol_arm_2][a] + 1", "[enrol_arm_2][a] > -1", "[enrol_arm_2][n] = 0", "[enrol_arm_2][n] + 1",
                     "[a] = 0", "[a] < 5", "[a] + 1", "[a] > -1", "[b] + 1", "[b] < 5", "[n] = 0", "[n] < 5", "[n] + 1", "[n] > -1", "[blank] + 1", "[blank] = 0",
                     "[baseline_arm_1][yn] = 0", "[baseline_arm_1][dd] = 0", "[baseline_arm_1][dd] < 5", "[baseline_arm_1][cb(1)] = 0", "[baseline_arm_1][cb(1)] + 1", "[baseline_arm_1][s] = 0", "[baseline_arm_1][s] = ''", "[baseline_arm_1][blank] = 0", "[baseline_arm_1][blank] + 1", "[baseline_arm_1][blank] = ''",
                     "[baseline_arm_1][nc] + 1", "[baseline_arm_1][nc] = 0", "[followup_arm_1][nc] + 1", "[followup_arm_1][nc] = 0", "[yn] = 0", "[dd] = 0", "[cb(1)] = 0", "[nc] + 1", "[nc] = 0"]
OPEN_GROUPS.append(("9 form-url and DAG", len(OPEN_EXPRESSIONS)))
# 9. smart variables that depend on where REDCap runs
OPEN_EXPRESSIONS += ["[form-url:pr]", "[form-url:rep]", "[form-url:pr] <> ''", "[form-url:rep] <> ''", "[record-dag-name]", "[record-dag-name] = ''", "[record-dag-id]", "[record-dag-label]", "[record-dag-label] = 'Group A'", "[is-form]", "[survey-queue-url]"]
EXPRESSIONS += OPEN_EXPRESSIONS

# --- open questions (third round): appended, so the ids of the probes above are unchanged -------------------------------------------
THIRD_EXPRESSIONS = []
# 3. TRUE / True / FALSE (case) on the server and the page
THIRD_EXPRESSIONS += ["TRUE", "True", "TRUE = 1", "if(True, 1, 0)", "FALSE"]
# 4. numeric text of 309 and more digits (9...9 is infinity as a float; 1 followed by 308 zeros is the largest power of ten a float holds)
_NINES_309, _NINES_400, _POWER_308 = "9" * 309, "9" * 400, "1" + "0" * 308
THIRD_EXPRESSIONS += ["'%s' * 1" % _NINES_309, "'%s' * 1" % _NINES_400, "'%s' * 1" % _POWER_308, "concat('%s' * 1,'')" % _NINES_309, "concat('%s' * 1,'')" % _NINES_400, "concat('%s' * 1,'')" % _POWER_308, "concat('%s','')" % _NINES_309]
# 5. rounding to a negative zero
THIRD_EXPRESSIONS += ["round(-0.0001,2)", "concat(round(-0.0001,2),'')", "round(-0.4)"]
EXPRESSIONS += THIRD_EXPRESSIONS

# --- open questions (fourth round): appended, so the ids of the probes above are unchanged ------------------------------------------
# number-like text in fields (record r6): a sign or a separator inside a radix literal, a space, plain hex, hex past the range of a double
NUMBER_LIKE_VALUES = {"w1": "0x-1", "w2": "0x1_0", "w3": "0b 1", "w4": "0x10", "w5": "0x" + "f" * 300}
_DIGITS_4400 = "1" + "0" * 4400   # past Python's 4300-digit limit for int()
FOURTH_EXPRESSIONS = []
# 1. mod of an integer past 2^53, and of negative operands
FOURTH_EXPRESSIONS += ["mod(9007199254740993, 2)", "mod(9007199254740993, 2) = 1", "mod(-7, 3)", "mod(-7, 3) = -1", "mod(7, -3)", "mod(7, -3) = 1"]
# 2. calcdate of a date with a digit separator or non-ASCII digits, and a plain one
FOURTH_EXPRESSIONS += ["calcdate('2_024-01-01', 1, 'd')", "calcdate('\uff12\uff10\uff12\uff14-01-01', 1, 'd')", "calcdate('2024-01-01', 1, 'd')", "calcdate('2024-01-01', 1, 'd') = '2024-01-02'"]
# 3. dayoftheweek of texts strtotime reads and ISO dates do not (and the other way round)
FOURTH_EXPRESSIONS += ["dayoftheweek('%s')" % text for text in ("20240101", "2024-W01-1", "2024-01-01 10:00", "2024-01-01", "2024-02-30", "2024-1-1", "2024/01/01", "01/02/2024", "2024-01-01T10:00", "2024-13-01", "tomorrow", "abc", "2024-01-01x", " 2024-01-01")]
# 4. a number literal of more than 4300 digits
FOURTH_EXPRESSIONS += [_DIGITS_4400, _DIGITS_4400 + " > 1", "[a] < " + _DIGITS_4400, "concat(%s,'')" % _DIGITS_4400, _DIGITS_4400 + " = " + _DIGITS_4400]
# 5. the page's text-to-number of number-like field values; powers that divide by zero or overflow negatively; a rounded negative zero
FOURTH_EXPRESSIONS += ["[%s] * 1" % variable for variable in NUMBER_LIKE_VALUES] + ["[%s] * 1 = 16" % variable for variable in NUMBER_LIKE_VALUES] + ["[w4] + 1", "[w4] - 1", "[w5] * 1 > 1"]
FOURTH_EXPRESSIONS += ["(-10)^(309)", "(-10)^(309) < 0", "(0)^(-1) > 1", "round(-0.0001,2) = 0", "roundup(-0.0001,2)", "rounddown(0.0001,2)", "round(-0.0001)", "concat(round(-0.0001),'')", "concat(roundup(-0.0001,2),'')"]
EXPRESSIONS += FOURTH_EXPRESSIONS

SMART_AND_EVENTS = """
[event-name] = 'baseline_arm_1'|[event-name] = 'followup_arm_1'|[arm-name] = 'Arm 1'|[arm-label] = 'Arm 1'|[instrument-label] = 'pr'|[user-name] = ''|[project-id] = 1|[redcap-version] <> ''|[is-form] = 1|[is-survey] = 0|[record-dag-name] = ''|[first-event-name] = 'baseline_arm_1'|[last-event-name] = 'enrol_arm_2'|[previous-event-name] = 'baseline_arm_1'|[next-event-name] = 'followup_arm_1'|[event-id] > 0|[arm-number] = 2|[event-name] <> ''|[event-label] = 'Baseline'|[arm-number] = 1|[arm-label] = 'Arm 1'|[record-name] = 'r1'|[instrument-name] = 'pr'|[event-number] = 1
[baseline_arm_1][a] = 5|[followup_arm_1][a] = 7|[enrol_arm_2][a] = 9|[followup_arm_1][a] + [baseline_arm_1][a] = 12|[baseline_arm_1][a] = [followup_arm_1][a]|[enrol_arm_2][a] = ''|[followup_arm_1][a] = ''
[visit_arm_1][vv] = 'p'|[visit_arm_1][vv][1] = 'p'|[visit_arm_1][vv][2] = 'q'|[visit_arm_1][vv][last-instance] = ''|[visit_arm_1][vv][first-instance] = 'p'|[visit_arm_1][vn][last-instance] = 5|[visit_arm_1][vn][9] = ''
[rv] = 'x'|[followup_arm_1][rv] = 'x'|[baseline_arm_1][rv] = 'x'|[rv][2] = 'y'|[rv][1] = 'x'|[rv][last-instance] = 'x'|[rv][first-instance] = 'x'|[rv][9] = ''|[rv][9] <> 'x'|[rcb(1)] = '1'|[rcb(1)][2] = '0'|[rcb(1)] = ''|[rcb(1)][3] = '1'|[rcb(2)][last-instance] = '1'|[rcb(1)][9] = ''
[baseline_arm_1][rv][2] = 'y'|[baseline_arm_1][rv][last-instance] = 'x'|[baseline_arm_1][rcb(1)][1] = '1'|[baseline_arm_1][rn][3] = 30|[baseline_arm_1][rn][2] = ''|[baseline_arm_1][rn][2] = 0
[rn][1] + [rn][3] = 40|[rn][1] + [rn][2] = 10|[rn][1] > [rn][2]|[rv][1] = [rv][3]|[rv][current-instance] = 'x'
""".replace("\n", "|").split("|")
SMART_AND_EVENTS = [item.strip() for item in SMART_AND_EVENTS if item.strip()]

CALCTEXTS = """
if([a] > 3, 'big', 'small')|concat([s], '-', [a])|[a] + 1|if([blank] = '', 'blank', 'x')|round([n], 1)|[s]|[a] = 5|upper([s])|''|[a] / [b]|if([a] > 3, [a], 'none')|datediff([dymd], 'today', 'd')|trim([s])|[blank]|concat([a], [b])|left([s], 2)|[a] + [b] + '1'|if([cb(1)] = 1, 'one', 'none')
""".replace("\n", "|").split("|")
CALCTEXTS = [item.strip() for item in CALCTEXTS if item.strip()]
# second round (appended: ids unchanged)
CALCTEXTS += ["-exponential(1000)", "exponential(1000)", "exponential(1000) - exponential(1000)", "-exponential(1000) < 0", "(0-1)*exponential(1000)",
              "010", "08", "0x10", "1e3", "1E3", ".5", "5.", "-0", "1_000", "010 = 10", "08 = 8", "1e3 = 1000", "0b11", "1e", "007",
              "2.0", "4/2", "1/3", "0.1+0.2", "1e20", "1e-7", "1e15", "1e14", "123456789012345678", "0.00001", "2/3", "10/4", "-1/3", "3.10", "0.1*3", "2^0.5", "(2)^(0.5)", "(10)^(15)", "(10)^(-7)", "1e300*1e10", "[n]*1e6", "[a]/3", "[n]/3", "round(1/3,5)", "round(2.50)", "round(2.0)", "abs(-2.0)", "sum(1.0,1.0)", "min(2.0,3)", "if(1=1,2.0,3)", "if(1=1,4/2,3)",
              "concat(2.0,'x')", "concat(4/2,'x')", "concat(1e3,'')", "concat(1/3,'x')", "concat(0.1+0.2,'x')", "concat(1e20,'x')", "concat(1e-7,'x')", "concat(5.0,'')", "concat(1e15,'')", "concat(-0,'')", "concat(2.50,'')", "concat(-1/3,'')", "concat(1e300*1e10,'')", "concat(-exponential(1000),'')",
              "min(1,false)", "max(false,2)", "mean(1,false,3)", "sum([blank],2)", "sum(false,2)", "median(1,false,3)", "stdev(1,false,3,5)", "min(false,false)", "mean(false,false)", "sum(1,true)", "min(1,'')", "min(1,'a')", "mean(1,'a',3)",
              "[baseline_arm_1][a] + 1", "[baseline_arm_1][a] = 0", "[baseline_arm_1][a]", "[followup_arm_1][b] + 1", "[followup_arm_1][b]", "[a] + 1", "[b] + 1", "[baseline_arm_1][blank]", "[baseline_arm_1][s]"]
for _variable in ("u1", "u2", "u3", "u4"):
    _x = "[%s]" % _variable
    CALCTEXTS += ["length(%s)" % _x, "left(%s,1)" % _x, "right(%s,1)" % _x, "mid(%s,2,1)" % _x, "mid(%s,1,2)" % _x, "find('a',%s)" % _x, "find('c',%s)" % _x, "upper(%s)" % _x, "lower(%s)" % _x, "trim(%s)" % _x, "contains(%s,'a')" % _x, "replace_text(%s,'a','z')" % _x, "%s" % _x, "concat(%s,'|')" % _x]
CALCTEXTS += ["length([u5])", "trim([u5])", "length(trim([u5]))", "upper([u5])", "lower([u5])", "[u5]", "upper([u1]) = '\u00c9'", "lower([u2]) = '\u00e4bc'", "upper([u2])", "left([u3],1)", "right([u4],1)", "[form-url:pr]", "[form-url:rep]", "[record-dag-name]", "[record-dag-id]", "[record-dag-label]"]
# third round (appended): 1. a leading plus, 2. ordering comparisons of a cut multibyte character (the server cuts bytes: left([u3],1) is one byte of a 3-byte character)
CALCTEXTS += ["+5", "+[a]", "concat(+5,'')", "+[s]",
              "if(left([u3],1) < 'z', 'lt', 'ge')", "if(left([u3],1) > left([u3],2), 'gt', 'le')", "if(left([u4],1) < left([u3],1), 'lt', 'ge')", "if(left([u3],1) = left([u3],1), 'eq', 'ne')"]
# fourth round (appended): the text of the answers above (a calculation keeps 14 digits; @CALCTEXT keeps the text)
CALCTEXTS += ["mod(9007199254740993, 2)", "mod(-7, 3)", "mod(7, -3)", "dayoftheweek('20240101')", "dayoftheweek('2024-W01-1')", "dayoftheweek('2024-01-01 10:00')", "dayoftheweek('2024-01-01')", "dayoftheweek('2024-02-30')",
              _DIGITS_4400, "concat(%s,'')" % _DIGITS_4400] + ["[%s] * 1" % variable for variable in NUMBER_LIKE_VALUES] + ["[w4] + 1", "(-10)^(309)", "(0)^(-1)", "round(-0.0001,2)", "round(-0.0001)", "roundup(-0.0001,2)"]
IF_CONDITIONS = {
    "pr": ["[a] = 5", "[a] > [b]", "[blank] = ''", "[s] = 'abc'", "contains([s], 'b')", "[cb(1)] = 1", "[dd] = 2", "datediff([dymd], '2024-03-10', 'd') > 20", "[event-name] = 'baseline_arm_1'",
           "[followup_arm_1][a] = 7", "[rv][2] = 'y'", "[a]", "[a] = 5 and [b] = 0", "[a] <> [b]", "[a] = 'NA'",
           "[instrument-name] = 'pr'", "[instrument-label] = ''", "[first-instance] = ''", "[last-instance] = ''"],
    "rep": ["[rv] = 'x'", "[current-instance] = 2", "[rn][previous-instance] = 10", "[rcb(1)] = '1'", "[a] = 5", "[rv][last-instance] = 'x'", "[first-instance] = 1", "[last-instance] = 3", "[last-instance] = 2", "[instrument-name] = 'rep'", "[instrument-label] = ''"],
    "vis": ["[vv] = 'p'", "[current-instance] = 2", "[vn][last-instance] = 5"],
}
# form display logic: (logic, form, events it applies in)
FDL_RULES = [("[a] = 5", "pr", ["baseline_arm_1", "followup_arm_1"]), ("[cb(1)] = 1", "pr", ["baseline_arm_1"]), ("[a] > 3", "rep", ["baseline_arm_1"]),
             ("[followup_arm_1][a] = 7", "demo", ["followup_arm_1"]), ("[event-name] = 'enrol_arm_2'", "demo", ["enrol_arm_2"]), ("[nc] = 3.5", "pr", ["followup_arm_1"]),
             ("[a] = 5", "demo", ["baseline_arm_1"]), ("[s] = 'abc'", "demo", ["baseline_arm_1"]),
             ("[vn] > 1", "vis", ["visit_arm_1"]), ("[rn] > 5", "rep", ["baseline_arm_1"]),
             ("[instrument-name] = 'pr'", "pr", ["enrol_arm_2"])]   # the only rule of pr in enrol_arm_2: does FDL logic know its form?
REPEATING_CALCS = {"rep": ["[rn] * 2", "[rn] + [rn][previous-instance]", "[a] + [rn]", "if([rcb(1)] = 1, 1, 0)", "[rn][last-instance] - [rn]", "sum([rn], [rn][next-instance])", "[current-instance] * 10", "[rn] / [rn][previous-instance]"],
                   "vis": ["[vn] + 1", "[vn][previous-instance] + [vn]", "[vn][first-instance] * 2", "[current-instance] + [vn]", "[baseline_arm_1][a] + [vn]"]}
# third round (appended): @CALCTEXT on the repeating form (it runs per saved instance): [form-url:rep] of the instances above 1 (no @DEFAULT can show it: they have data)
REPEATING_CALCTEXTS = {"rep": ["[form-url:rep]", "[form-url:pr]"]}
CALCDATES = ["[dymd], 3, 'd'", "[dymd], -1, 'M'", "'2024-02-29', 1, 'y'", "[blank], 1, 'd'", "[dymd], 1, 'y'", "[dymd], 2, 'M'", "[dt], 1, 'h'", "[dymd], 7, 'd', 'date'",
             "[dymd], 1000000000, 'd'", "[dymd], 100000, 'y'", "[dymd], -100000, 'y'", "[dymd], 1000000, 'M'", "[dymd], 3000000, 'd'", "[dymd], -1000000, 'd'", "[dt], 1000000000, 'h'", "[dymd], 1e9, 'd'", "[dymd], 8000, 'y'", "[dymd], 7980, 'y'"]
# fourth round (appended): a digit separator and non-ASCII digits in the date, and the plain date
CALCDATES += ["'2_024-01-01', 1, 'd'", "'\uff12\uff10\uff12\uff14-01-01', 1, 'd'", "'2024-01-01', 1, 'd'"]

INSTANCE_PROBES = """
[rv] = 'x'|[rn] > 5|[rv][current-instance] = 'x'|[rv][previous-instance] = 'x'|[rv][next-instance] = 'y'|[rv][first-instance] = 'x'|[rv][last-instance] = 'x'|[rv][1] = 'x'|[rv][2] = 'y'|[rv][9] = ''
[current-instance] = 2|[previous-instance] = ''|[previous-instance] = 1|[next-instance] = 3|[next-instance] = ''|[first-instance] = 1|[last-instance] = 3|[rn][current-instance] > 5
[rcb(1)] = '1'|[rcb(1)] = ''|[rcb(1)] = '0'|[rcb(2)][previous-instance] = '0'|[rcb(1)][previous-instance] = '1'|[rcb(1)][next-instance] = '0'|[rcb(1)][last-instance] = '1'|[rcb(2)][first-instance] = '0'
[a] = 5|[a] = ''|[s] = 'abc'|[cb(1)] = '1'|[baseline_arm_1][rv] = 'x'|[baseline_arm_1][rv][2] = 'y'|[followup_arm_1][a] = 7|[vv] = ''|[vv] = 'p'|[visit_arm_1][vv] = 'p'|[visit_arm_1][vv][2] = 'q'
[rn] + [rn][previous-instance]|[rn] + [rn][previous-instance] > 20|[rv][first-instance] = 'z'|[rv][last-instance] = 'z'|[rv][previous-instance] = ''|[rv][next-instance] = 'z'|[rcb(2)][first-instance] = '1'|[rcb(2)][last-instance] = '1'|[rv][previous-instance] = 'x'|[rv][next-instance] = 'x'|[rn][previous-instance] = 10|[rv] = [rv][previous-instance]|[rv][last-instance] = [rv]|[rv][first-instance] = [rv]|[rn][next-instance] = ''
[event-name] = 'baseline_arm_1'|[event-label] = 'Baseline'|[instrument-name] = 'rep'|[record-name] = 'r1'|[is-instance] = 1|[rn] = ''|[rv] <> ''|isnumber([rn])|if([rn] > 5, 'a', 'b') = 'a'|datediff([dymd], 'today', 'y') > 0
""".replace("\n", "|").split("|")
INSTANCE_PROBES = [item.strip() for item in INSTANCE_PROBES if item.strip()]
INSTANCE_PROBES += ["[previous-instance]", "[next-instance]", "[previous-instance] <> ''", "[next-instance] <> ''", "[previous-instance] = 2", "[next-instance] = 2", "[previous-instance] = 0", "[previous-instance] + 1 = 1",
                    "[rv][previous-instance] = ''", "[rv][next-instance] = ''", "[rv][previous-instance] <> ''", "[rn][previous-instance] = ''", "[rn][next-instance] = ''", "[rn][next-instance] + 1", "[rv][previous-instance]", "[rv][next-instance]", "[rn][previous-instance] + [rn]"]
INSTANCE_PROBES += ["[form-url:rep]", "[form-url:pr]", "[form-url:demo]", "[form-url:rep] <> ''", "[record-dag-name]", "[record-dag-name] = ''", "[record-dag-id]", "[record-dag-label]", "[record-dag-label] = 'Group A'", "[is-form]", "[current-instance] + 0"]

EVENT_INSTANCE_PROBES = """
[vv] = 'p'|[vn] > 1|[vv][previous-instance] = 'p'|[vv][next-instance] = 'q'|[vn][last-instance] = 5|[vn][first-instance] = 1|[vv][1] = 'p'|[vv][2] = 'q'|[vv][9] = ''
[current-instance] = 2|[previous-instance] = ''|[next-instance] = ''|[vv] = [vv][previous-instance]|[vn] + [vn][previous-instance] > 2|[vv] = ''
[a] = 5|[a] = ''|[baseline_arm_1][a] = 5|[followup_arm_1][a] = 7|[rv] = 'x'|[baseline_arm_1][rv] = 'x'|[baseline_arm_1][rv][2] = 'y'|[baseline_arm_1][rcb(1)][1] = '1'
[event-name] = 'visit_arm_1'|[event-label] = 'Visit'|[arm-number] = 1|[instrument-name] = 'vis'|[visit_arm_1][vv][2] = 'q'
""".replace("\n", "|").split("|")
EVENT_INSTANCE_PROBES = [item.strip() for item in EVENT_INSTANCE_PROBES if item.strip()]
EVENT_INSTANCE_PROBES += ["[previous-instance]", "[next-instance]", "[previous-instance] = 1", "[next-instance] = 3", "[previous-instance] = 2", "[next-instance] = 2", "[previous-instance] <> ''", "[next-instance] <> ''", "[previous-instance] = ''", "[next-instance] = ''",
                          "[vv][previous-instance] = ''", "[vv][next-instance] = ''", "[vn][previous-instance] = ''", "[vn][next-instance] = ''", "[vn][next-instance] + 1", "[vv][previous-instance]"]
EVENT_INSTANCE_PROBES += ["[form-url:vis]", "[form-url:pr]", "[form-url:vis] <> ''", "[record-dag-name]", "[record-dag-label]", "[record-dag-label] = 'Group A'"]

# smart variables of the events, asked in every event of both arms: (id prefix, kinds, form, events)
EVENT_SMART = """
[event-number]|[event-number] = 1|[event-number] = 2|[event-number] = 3|[event-number] = 4|[event-number] > 1|[event-number] * 10
[previous-event-name]|[previous-event-name] = ''|[previous-event-name] = 'baseline_arm_1'|[previous-event-name] = 'followup_arm_1'|[previous-event-name] = 'visit_arm_1'|[previous-event-name] = 'enrol_arm_2'
[next-event-name]|[next-event-name] = ''|[next-event-name] = 'followup_arm_1'|[next-event-name] = 'visit_arm_1'|[next-event-name] = 'enrol_arm_2'|[next-event-name] = 'baseline_arm_1'
[first-event-name]|[first-event-name] = 'baseline_arm_1'|[first-event-name] = 'enrol_arm_2'|[last-event-name]|[last-event-name] = 'enrol_arm_2'|[last-event-name] = 'visit_arm_1'
[event-label]|[event-label] = 'Enrol'|[event-label] = 'Visit'|[event-name]|[event-name] = 'enrol_arm_2'|[arm-number]|[arm-number] = 2|[arm-name]|[arm-name] = 'Arm 2'|[arm-label]|[event-id] > 0
[previous-event-label]|[next-event-label]|[first-event-label]|[last-event-label]|[previous-event-label] = 'Visit'|[next-event-label] = 'Enrol'
""".replace("\n", "|").split("|")
EVENT_SMART = [item.strip() for item in EVENT_SMART if item.strip()]


# --- records ----------------------------------------------------------------------------------------------------------------

RECORDS = [
    {   # everything set; three instances of rep, three of the repeating event
        "name": "r1",
        "events": {
            "baseline_arm_1": {"a": "5", "b": "0", "s": "abc", "n": "3.5", "dymd": "2024-02-10", "ddmy": "2024-02-10", "dmdy": "2024-02-10", "dt": "2024-02-10 14:30", "cb": ["1", "3"], "yn": "1", "dd": "2", "pr_complete": "2", "demo_complete": "0", "t1": "08:00", "hgt": "170", "wgt": "65"},
            "followup_arm_1": {"a": "7", "n": "-2", "cb": [], "pr_complete": "1"},
            "enrol_arm_2": {"a": "9"},
        },
        "repeat": {
            "baseline_arm_1": {"rep": {"1": {"rv": "x", "rn": "10", "rcb": ["1"], "rep_complete": "2"}, "2": {"rv": "y", "rcb": []}, "3": {"rv": "x", "rn": "30", "rcb": ["2"]}}},
            "visit_arm_1": {"": {"1": {"vv": "p", "vn": "1", "vis_complete": "0"}, "2": {"vv": "q", "vn": "2", "vis_complete": "1"}, "3": {"vn": "5"}}},
        },
    },
    {   # missing data codes in numeric, choice and date fields, and comma decimals
        "name": "r4",
        "events": {"baseline_arm_1": {"a": "NA", "s": "NI", "dd": "NA", "yn": "NA", "dymd": "NA", "nc": "3,5"}, "followup_arm_1": {"a": "5", "nc": "2,25", "dd": "2"}},
        "repeat": {},
    },
    {"name": "r2", "events": {}, "repeat": {}},   # nothing but the id
    {   # a gap in the instances (no instance 1), padded text, zero
        "name": "r3",
        "events": {"baseline_arm_1": {"a": "5", "s": "  padded ", "n": "0", "cb": ["2"]}},
        "repeat": {"baseline_arm_1": {"rep": {"2": {"rv": "z", "rn": "5"}}}},
    },
    {   # instances 1 and 3 saved, 2 not (a gap) in the repeating form and in the repeating event; times; a second-arm event
        "name": "r5",
        "events": {"baseline_arm_1": {"a": "5", "n": "3.5", "s": "abc", "t1": "08:00", "t2": "10:30", "hgt": "180", "wgt": "81", "dymd": "2024-02-10", "dt": "2024-02-10 14:30", "demo_complete": "2"}, "followup_arm_1": {"a": "7"}, "enrol_arm_2": {"a": "4"}},
        "repeat": {"baseline_arm_1": {"rep": {"1": {"rv": "x", "rn": "10"}, "3": {"rv": "y", "rn": "30"}}},
                   "visit_arm_1": {"": {"1": {"vv": "p", "vn": "1"}, "3": {"vv": "r", "vn": "3"}}}},
    },
    {   # non-ASCII text (second round)
        "name": "r6",
        "events": {"baseline_arm_1": {**UNICODE_VALUES, **NUMBER_LIKE_VALUES}},   # also the only record in a data access group (see "dag" in build())
        "repeat": {},
    },
]

# texts for @DEFAULT / @SETVALUE (piped as DataEntry does when it draws a form)
ACTION_TAG_TEXTS = ["abc", "[a]", "ID-[s]", "[a][b]", "[followup_arm_1][a]", "[baseline_arm_1][a]-[n]", "[event-name]", "[record-name]", "[cb(1)]", "[s]", "[nothere]", "", "x [a] y [b]", "[visit_arm_1][vv][last-instance]", "[dd]", "[yn]", "[dd:value]", "[cb]", "id [followup_arm_1][dd]", "[nc]", "[b]", "[nope][b]", "[a][a]", "[nope][s]"]

# annotations as REDCap's drawn form reads them (probe kind "tagraw": the whole annotation; the value the form puts in the field)
TAGRAW_ANNOTATIONS = ["@DEFAULT='x'", "@PREFILL='x'", "@SETVALUE='x'", "@default='x'", "@Default='x'", "@prefill='x'", "@setvalue='x'", "@DEFAULT=x", "@DEFAULT=\"x\"", "@DEFAULT = 'x'", "@DEFAULT= \"x\"", "@DEFAULT =x", "@DEFAULT=''", "@DEFAULT=\"\"", "@DEFAULT=' '",
                      "@DEFAULT='x' @DEFAULT='y'", "@DEFAULT='x' @SETVALUE='y'", "@DEFAULT='x' @PREFILL='y'", "@PREFILL='x' @SETVALUE='y'", "@SETVALUE='y' @PREFILL='x'", "@SETVALUE=y", "@PREFILL=y", "@PREFILL=\"y\"", "@SETVALUE=\"y\"",
                      "@DEFAULT='it\"s'", "@DEFAULT=\"it's\"", "@DEFAULT='it's'", "foo @DEFAULT='x'", "foo@DEFAULT='x'", "@DEFAULT-X='x'", "@DEFAULT('x')", "@DEFAULT:'x'", "@DEFAULT,'x'", "@DEFAULT='x',@HIDDEN", "@HIDDEN @DEFAULT='x'", "@DEFAULT='x'@HIDDEN", "@DEFAULT='a,b'", "@DEFAULT='  x  '", "@DEFAULT='x\ny'", "@DEFAULT='x<br>y'",
                      "@DEFAULT='[event-name]'", "@DEFAULT='[event-label]'", "@DEFAULT='[baseline_arm_1][a]'", "@DEFAULT='[followup_arm_1][a]'", "@DEFAULT='[a]'", "@DEFAULT='[a][1]'", "@DEFAULT='[a][2]'", "@DEFAULT='[rv][1]'", "@DEFAULT='[rv][2]'", "@DEFAULT='[rv][3]'", "@DEFAULT='[rv][9]'", "@DEFAULT='[rv][last-instance]'", "@DEFAULT='[rv][first-instance]'", "@DEFAULT='[rv][current-instance]'", "@DEFAULT='[rv]'",
                      "@DEFAULT='[baseline_arm_1][rv][2]'", "@DEFAULT='[baseline_arm_1][rv]'", "@DEFAULT='[visit_arm_1][vv][2]'", "@DEFAULT='[event-name][a]'", "@DEFAULT='[event_name][a]'", "@DEFAULT='[baseline_arm_1][a][1]'", "@DEFAULT='[s][1]-[s][2]'", "@DEFAULT='[a]-[b]'", "@DEFAULT='[previous-instance]'", "@DEFAULT='[current-instance]'",
                      "@PREFILL='[a][1]'", "@PREFILL='[a][2]'", "@PREFILL='[rv][2]'", "@PREFILL='[rv][1]'", "@PREFILL='[event-name]'", "@PREFILL='[baseline_arm_1][a]'", "@SETVALUE='[rv][2]'", "@SETVALUE='[rv][1]'", "@SETVALUE='[a][2]'", "@SETVALUE='[baseline_arm_1][rv][2]'", "@SETVALUE='[rv][last-instance]'",
                      "@DEFAULT='@TODAY'", "@DEFAULT=@TODAY", "@TODAY", "@DEFAULT='[today]'", "@DEFAULT='[user-name]'", "@DEFAULT='[record-name]'", "@DEFAULT='1,3'", "@IF([a] = 5, @DEFAULT='yes', @DEFAULT='no')", "@DEFAULT=\"[a]\"", "@DEFAULT='[nothere]'", "@DEFAULT='[demo_complete]'", "@DEFAULT='[cb(1)]'", "@DEFAULT='[dd:value]'", "@DEFAULT='[dd:label]'",
                      # @IF around the value tags (DataEntry resolves @IF with the page's form and instance before reading them)
                      "@IF([a] = 5, @SETVALUE='A', '')", "@IF([a] = 1, @SETVALUE='A', '')", "@IF([a] = 5, @PREFILL='P', @DEFAULT='D')", "@IF([a] = 1, @PREFILL='P', @DEFAULT='D')",
                      "@DEFAULT='x' @IF([a] = 1, @SETVALUE='y', '')", "@DEFAULT='x' @IF([a] = 5, @SETVALUE='y', '')", "@IF([a] = 5, @IF([b] = 0, @SETVALUE='ab', @SETVALUE='a'), @DEFAULT='n')",
                      "@IF([current-instance] = 2, @DEFAULT='two', @DEFAULT='other')", "@IF([instrument-name] = 'rep', @DEFAULT='r', @DEFAULT='p')", "@IF([first-instance] = 1, @DEFAULT='f1', @DEFAULT='f0')",
                      "@IF([last-instance] = 3, @DEFAULT='l3', @DEFAULT='lx')", "@IF([instrument-label] = '', @DEFAULT='nolabel', @DEFAULT='label')",
                      # labels and values of a repeating field's given instance, and [new-instance]
                      "@DEFAULT='[dd:label][1]'", "@DEFAULT='[rcb:label][2]'", "@DEFAULT='[rcb:value][2]'", "@DEFAULT='[rcb:label][1]'", "@DEFAULT='[rv:value][2]'", "@DEFAULT='[rcb:label]'",
                      "@DEFAULT='[rv][new-instance]'", "@DEFAULT='[a][new-instance]'", "@SETVALUE='[rcb:label][1]'", "@DEFAULT='[baseline_arm_1][rcb:label][2]'"]
# third round (appended): [form-url] of the instances above 1, [new-instance] of a form with no saved instance, a clock tag inside @IF
TAGRAW_ANNOTATIONS += ["@DEFAULT='[form-url:rep]'", "@DEFAULT='[form-url:pr]'",
                       "@DEFAULT='[new-instance]'", "@DEFAULT='[rv][new-instance]'",
                       "@IF([a] = 5, @TODAY, '')", "@IF([a] = 5, @NOW, @DEFAULT='n')"]


# --- derived ----------------------------------------------------------------------------------------------------------------


def probes():
    """[{id, field, kind, form, logic, events}] in a stable order."""
    if CLASSIC:
        return classic_probes()
    if NOREPEAT:
        return norepeat_probes()
    if CROSS:
        return cross_probes()
    result = []
    for index, logic in enumerate(EXPRESSIONS):
        result.append({"id": "e%d" % index, "field": "pr_%d" % index, "kind": "branching", "form": "pr", "logic": logic, "events": ["baseline_arm_1", "followup_arm_1"]})
        result.append({"id": "c%d" % index, "field": "pc_%d" % index, "kind": "calc", "form": "pr", "logic": logic, "events": ["baseline_arm_1", "followup_arm_1"]})
    for index, logic in enumerate(CALCTEXTS):
        result.append({"id": "t%d" % index, "field": "pt_%d" % index, "kind": "calctext", "form": "pr", "logic": logic, "events": ["baseline_arm_1", "followup_arm_1"]})
    for index, logic in enumerate(CALCDATES):
        result.append({"id": "d%d" % index, "field": "pd_%d" % index, "kind": "calcdate", "form": "pr", "logic": logic, "events": ["baseline_arm_1", "followup_arm_1"]})
    for index, text in enumerate(ACTION_TAG_TEXTS):
        result.append({"id": "df%d" % index, "field": "pdf_%d" % index, "kind": "default", "form": "pr", "logic": text, "events": ["baseline_arm_1", "followup_arm_1"]})
        result.append({"id": "sv%d" % index, "field": "psv_%d" % index, "kind": "setvalue", "form": "pr", "logic": text, "events": ["baseline_arm_1", "followup_arm_1"]})
    for index, annotation in enumerate(TAGRAW_ANNOTATIONS):
        result.append({"id": "tg%d" % index, "field": "ptg_%d" % index, "kind": "tagraw", "form": "pr", "logic": annotation, "events": ["baseline_arm_1", "followup_arm_1"]})
        result.append({"id": "tr%d" % index, "field": "ptr_%d" % index, "kind": "tagraw", "form": "rep", "logic": annotation, "events": ["baseline_arm_1"]})
    for name, _label, _arm, _arm_name, _repeating, event_forms in EVENTS:
        if True:
            for form in event_forms:
                result.append({"id": "g_%s_%s" % (name, form), "field": "form:" + form, "kind": "fdl", "form": form, "logic": "", "events": [name]})
    for form, logics in REPEATING_CALCS.items():
        for index, logic in enumerate(logics):
            result.append({"id": "cr%s%d" % (form, index), "field": "pcr_%s_%d" % (form, index), "kind": "calc", "form": form, "logic": logic, "events": {"rep": ["baseline_arm_1"], "vis": ["visit_arm_1"]}[form]})
    for form, logics in REPEATING_CALCTEXTS.items():
        for index, logic in enumerate(logics):
            result.append({"id": "ctr%s%d" % (form, index), "field": "pctr_%s_%d" % (form, index), "kind": "calctext", "form": form, "logic": logic, "events": ["baseline_arm_1"]})
    for form, conditions in IF_CONDITIONS.items():
        for index, logic in enumerate(conditions):
            result.append({"id": "f%s%d" % (form, index), "field": "pf_%s_%d" % (form, index), "kind": "if", "form": form, "logic": logic,
                           "events": {"pr": ["baseline_arm_1", "followup_arm_1"], "rep": ["baseline_arm_1"], "vis": ["visit_arm_1"]}[form]})
    for index, logic in enumerate(SMART_AND_EVENTS):
        result.append({"id": "s%d" % index, "field": "ps_%d" % index, "kind": "branching", "form": "pr", "logic": logic, "events": ["baseline_arm_1", "followup_arm_1"]})
    for index, logic in enumerate(INSTANCE_PROBES):
        result.append({"id": "i%d" % index, "field": "pi_%d" % index, "kind": "branching", "form": "rep", "logic": logic, "events": ["baseline_arm_1"]})
    for index, logic in enumerate(EVENT_INSTANCE_PROBES):
        result.append({"id": "v%d" % index, "field": "pv_%d" % index, "kind": "branching", "form": "vis", "logic": logic, "events": ["visit_arm_1"]})
    for index, logic in enumerate(EVENT_SMART):   # event smart variables in every event of both arms (pr is in baseline, followup, enrol; vis in visit)
        result.append({"id": "xb%d" % index, "field": "pxb_%d" % index, "kind": "branching", "form": "pr", "logic": logic, "events": ["baseline_arm_1", "followup_arm_1", "enrol_arm_2"]})
        result.append({"id": "xc%d" % index, "field": "pxc_%d" % index, "kind": "calc", "form": "pr", "logic": logic, "events": ["baseline_arm_1", "followup_arm_1", "enrol_arm_2"]})
        result.append({"id": "xv%d" % index, "field": "pxv_%d" % index, "kind": "branching", "form": "vis", "logic": logic, "events": ["visit_arm_1"]})
        result.append({"id": "xw%d" % index, "field": "pxw_%d" % index, "kind": "calc", "form": "vis", "logic": logic, "events": ["visit_arm_1"]})
    return result


def fields():
    """The project's fields as the TypeScript parser would report them (and for the Python model)."""
    items = []
    for form, definitions in FORM_DEFINITIONS:
        for variable, kind, validation, choices in definitions:
            items.append({"variable": variable, "type": kind, "form": form, "branching": "", "annotation": "", "calc": "", "validation": validation, "choices": choices or []})
    for probe in probes():
        if probe["kind"] in ("fdl", "tagraw"):
            continue
        annotation = {"calctext": "@CALCTEXT(%s)", "calcdate": "@CALCDATE(%s)", "if": "@IF(%s, @HIDDEN, @READONLY)", "default": "@DEFAULT='%s'", "setvalue": "@SETVALUE='%s'"}[probe["kind"]] % probe["logic"] if probe["kind"] in ("calctext", "calcdate", "if", "default", "setvalue") else ""
        items.append({"variable": probe["field"], "type": "calc" if probe["kind"] == "calc" else "text", "form": probe["form"],
                      "branching": probe["logic"] if probe["kind"] == "branching" else "", "annotation": annotation, "calc": probe["logic"] if probe["kind"] == "calc" else "",
                      "validation": "date_ymd" if probe["kind"] == "calcdate" else "", "choices": []})
    return items


def parsed():
    forms = list(FORMS)
    return {
        "forms": [{"id": form, "repeating": False} for form in forms],
        "fields": [{**{key: value for key, value in item.items() if key != "choices"}, "choices": [{"code": code, "label": "Option " + code} for code in item["choices"]]} for item in fields()],
        "events": [{"id": name, "label": label, "arm": arm, "armName": arm_name, "forms": list(event_forms), "repeating": repeating}
                   for name, label, arm, arm_name, repeating, event_forms in EVENTS],
        "repeatingInstruments": [{"form": form, "event": event} for form, event in REPEATING_INSTRUMENTS],
        "missingDataCodes": ["NA", "NI"],
        "missingDataLabels": {"NA": "Not applicable", "NI": "No information"},
        "formLogic": [{"logic": logic, "forms": [form], "formEvents": [{"form": form, "event": event} for event in events]} for logic, form, events in FDL_RULES],
    }


def repeating_xml():
    if not REPEATING_INSTRUMENTS and not any(event[4] for event in EVENTS):
        return ''
    text = '<redcap:RepeatingInstrumentsAndEvents>'
    for form, event in REPEATING_INSTRUMENTS:
        text += '<redcap:RepeatingInstruments><redcap:RepeatingInstrument redcap:UniqueEventName="%s" redcap:RepeatInstrument="%s" redcap:CustomLabel=""/></redcap:RepeatingInstruments>' % (event, form)
    for name, _label, _arm, _arm_name, repeating, _forms in EVENTS:
        if repeating:
            text += '<redcap:RepeatingEvent redcap:UniqueEventName="%s"/>' % name
    return text + '</redcap:RepeatingInstrumentsAndEvents>'


def odm():
    attribute = lambda text: quoteattr(text)  # noqa: E731
    out = ['<?xml version="1.0" encoding="UTF-8" ?>',
           '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:ds="http://www.w3.org/2000/09/xmldsig#" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:redcap="https://projectredcap.org" ODMVersion="1.3.1" FileOID="000-00-0000" FileType="Snapshot" Description="Synthetic" AsOfDateTime="2026-01-01T00:00:00" CreationDateTime="2026-01-01T00:00:00" SourceSystem="REDCap" SourceSystemVersion="16.0.56">',
           '<Study OID="Project.SYNTH"><GlobalVariables><StudyName>Synthetic</StudyName><StudyDescription>Synthetic</StudyDescription><ProtocolName>Synthetic</ProtocolName><redcap:MissingDataCodes>NA, Not applicable\nNI, No information</redcap:MissingDataCodes>' + repeating_xml() + '</GlobalVariables>',
           '<MetaDataVersion OID="Metadata.SYNTH" Name="Synthetic" redcap:RecordIdField="record_id">' + ('' if CLASSIC else '<Protocol>')]   # a classic project has no Protocol and no events in its ODM
    for index, (name, *_rest) in enumerate(EVENTS, 1):
        out.append('<StudyEventRef StudyEventOID="Event.%s" OrderNumber="%d" Mandatory="No"/>' % (name, index))
    if not CLASSIC:
        out.append('</Protocol>')
    for index, (name, label, arm, arm_name, repeating, event_forms) in enumerate(EVENTS):
        out.append('<StudyEventDef OID="Event.%s" Name=%s Type="Common" Repeating="%s" redcap:EventName=%s redcap:UniqueEventName="%s" redcap:ArmNum="%s" redcap:ArmName=%s redcap:DayOffset="%d" redcap:OffsetMin="0" redcap:OffsetMax="0">'
                   % (name, attribute(label), "Yes" if repeating else "No", attribute(label), name, arm, attribute(arm_name), index * 30))
        for order, form in enumerate(event_forms, 1):
            out.append('<FormRef FormOID="Form.%s" OrderNumber="%d" Mandatory="No" redcap:FormName="%s"/>' % (form, order, form))
        out.append('</StudyEventDef>')
    by_form = {}
    for item in fields():
        by_form.setdefault(item["form"], []).append(item)
    for form in FORMS:
        out.append('<FormDef OID="Form.%s" Name="%s" Repeating="No" redcap:FormName="%s"><ItemGroupRef ItemGroupOID="%s.group" Mandatory="No"/></FormDef>' % (form, form, form, form))
    for form in FORMS:
        out.append('<ItemGroupDef OID="%s.group" Name="%s" Repeating="No">' % (form, form))
        for item in by_form[form]:
            out.append('<ItemRef ItemOID="%s" Mandatory="No" redcap:Variable="%s"/>' % (item["variable"], item["variable"]))
        out.append('</ItemGroupDef>')
    for form in FORMS:
        for item in by_form[form]:
            kind = item["type"]
            extra = ""
            if item["validation"]:
                extra += ' redcap:TextValidationType="%s"' % item["validation"]
            if item["branching"]:
                extra += ' redcap:BranchingLogic=%s' % attribute(item["branching"])
            if kind == "calc":
                extra += ' redcap:Calculation=%s' % attribute(item["calc"])
            if item["annotation"]:
                extra += ' redcap:FieldAnnotation=%s' % attribute(item["annotation"])
            data_type = "text" if kind in ("checkbox", "dropdown", "calc") or not item["validation"] or item["validation"] == "time" else ("float" if item["validation"] == "number" else "date")
            out.append('<ItemDef OID="%s" Name="%s" DataType="%s" Length="999" redcap:Variable="%s" redcap:FieldType="%s"%s><Question><TranslatedText>%s</TranslatedText></Question>%s</ItemDef>'
                       % (item["variable"], item["variable"], "text" if kind == "calc" else data_type, item["variable"], kind, extra, item["variable"],
                          '<CodeListRef CodeListOID="%s.choices"/>' % item["variable"] if item["choices"] else ""))
    for item in fields():
        if item["choices"]:
            out.append('<CodeList OID="%s.choices" Name="%s" DataType="text">' % (item["variable"], item["variable"])
                       + ''.join('<CodeListItem CodedValue="%s"><Decode><TranslatedText>Option %s</TranslatedText></Decode></CodeListItem>' % (code, code) for code in item["choices"]) + '</CodeList>')
    out.append('</MetaDataVersion></Study></ODM>')
    return "\n".join(out) + "\n"

# --- the classic project (no events): `build classic` / `merge classic` ---------------------------------------------------------------

CLASSIC_EVENT = "event_1_arm_1"
CLASSIC_FORMS = ["main", "pr", "rep", "rep2", "late"]   # rep and rep2 are repeating instruments; pr holds the probes
CLASSIC_MAIN = [("record_id", "text", "", None), ("a", "text", "number", None), ("b", "text", "number", None), ("s", "text", "", None), ("n", "text", "number", None), ("blank", "text", "", None),
                ("dymd", "text", "date_ymd", None), ("cb", "checkbox", "", ["1", "2", "3"]), ("yn", "yesno", "", None), ("dd", "dropdown", "", ["1", "2", "3"])]
CLASSIC_REP = [("rv", "text", "", None), ("rn", "text", "number", None), ("rcb", "checkbox", "", ["1", "2", "3"])]
CLASSIC_REP2 = [("qv", "text", "", None), ("qn", "text", "number", None)]
CLASSIC_LATE = [("lv", "text", "", None), ("ln", "text", "number", None)]
CLASSIC_RECORDS = [
    {   # main has data; rep has instances 1 and 3 (a gap); rep2 and late have none
        "name": "c1",
        "events": {CLASSIC_EVENT: {"a": "5", "b": "0", "s": "abc", "n": "3.5", "dymd": "2024-02-10", "cb": ["1", "3"], "yn": "1", "dd": "2", "main_complete": "2"}},
        "repeat": {CLASSIC_EVENT: {"rep": {"1": {"rv": "x", "rn": "10", "rcb": ["1"], "rep_complete": "2"}, "3": {"rv": "y", "rn": "30", "rcb": ["2"]}}}},
    },
    {"name": "c2", "events": {}, "repeat": {}},   # nothing but the id
    {   # main and late have data; rep has instance 2 only
        "name": "c3",
        "events": {CLASSIC_EVENT: {"a": "5", "s": "  padded ", "n": "0", "cb": ["2"], "lv": "L", "ln": "4"}},
        "repeat": {CLASSIC_EVENT: {"rep": {"2": {"rv": "z", "rn": "5"}}}},
    },
    {   # rep2 has instances 1 and 2, rep none, main nothing
        "name": "c4",
        "events": {},
        "repeat": {CLASSIC_EVENT: {"rep2": {"1": {"qv": "q", "qn": "7"}, "2": {"qv": "r"}}}},
    },
]
CLASSIC_FDL_RULES = [("[a] = 5", "late", [CLASSIC_EVENT]), ("[lv] = 'L'", "main", [CLASSIC_EVENT]), ("[rn] > 5", "rep2", [CLASSIC_EVENT]), ("[s] = 'abc'", "rep", [CLASSIC_EVENT]), ("[qn] > 5", "late", [CLASSIC_EVENT])]
CLASSIC_EXPRESSIONS = """
[a] + [b]|[a] = 5|[blank] = ''|[s] = 'abc'|[a] > [b]|[n] * 2|[blank] + 1|[blank] = 0|[a] / [b]|min([a],[b])|round([n], 1)|if([a] > 3, 'big', 'small')|if([a] > 3, 1, 0)|[cb(1)] = 1|[cb(2)] = '0'|[dd] = 2|[yn] = 1|isnumber([a])|[s] < 'b'|'10' < '9'|10 < 9|concat([s], '-', [a])|upper([s])
datediff([dymd], 'today', 'd')|datediff([dymd], '2024-03-10', 'd')|[dymd] = '2024-02-10'|year([dymd]) = 2024|[main_complete]|[main_complete] = 2|[main_complete] = 0|[main_complete] = ''|[rep_complete] = 2|[rep_complete] = ''|[late_complete] = ''|[late_complete] = 0
[event-number]|[event-number] = 1|[event-number] = ''|[event-number] + 1|[event-name]|[event-name] = 'event_1_arm_1'|[event-name] = ''|[event-label]|[event-label] = 'Event 1'|[event-label] = ''|[arm-number]|[arm-number] = 1|[arm-name]|[arm-name] = 'Arm 1'|[arm-label]|[first-event-name]|[last-event-name]|[previous-event-name]|[next-event-name]|[previous-event-name] = ''|[next-event-name] = ''|[first-event-name] = 'event_1_arm_1'|[last-event-name] = 'event_1_arm_1'
[first-event-label]|[last-event-label]|[previous-event-label]|[next-event-label]|[event-id] > 0|[event-id]|[is-form]|[is-survey]|[user-name]|[project-id]|[redcap-version]|[record-name]|[record-name] = 'c1'|[instrument-name]|[instrument-name] = 'pr'|[instrument-label]|[is-instance]|[record-dag-name]|[record-dag-name] = ''|[record-dag-id]|[record-dag-label]
[event_1_arm_1][a] = 5|[event_1_arm_1][a]|[event_1_arm_1][blank] = ''|[event_1_arm_1][a] + 1|[event_1_arm_1][rv][1] = 'x'|[event_1_arm_1][rv][2] = ''|[event_1_arm_1][rv][last-instance] = 'y'|[event_1_arm_1][rn][3] = 30|[event_1_arm_1][cb(1)] = 1|[nothere][a] = 5|[event-1][a] = 5
[rv][1] = 'x'|[rv][2] = 'y'|[rv][2] = ''|[rv][3] = 'y'|[rv][9] = ''|[rv] = 'x'|[rv] = ''|[rv][last-instance] = 'y'|[rv][first-instance] = 'x'|[rv][last-instance] = ''|[rv][first-instance] = ''|[rv][current-instance] = 'x'|[rv][current-instance] = ''|[rv][previous-instance] = ''|[rv][next-instance] = ''|[rn][1] + [rn][3] = 40|[rn][1] + [rn][2] = 10|[rn][last-instance] + 1|[rn][first-instance] + 1|[rn] + 1|[rcb(1)] = '1'|[rcb(1)][3] = '0'|[rcb(1)] = ''|[rcb(1)][last-instance] = ''|[rcb(2)][last-instance] = '1'|[rcb(1)][1] = '1'|[rcb(1)][9] = ''
[qv][1] = 'q'|[qv][2] = 'r'|[qv][3] = ''|[qv] = ''|[qv] = 'q'|[qv][last-instance] = 'r'|[qv][first-instance] = 'q'|[qv][last-instance] = ''|[qv][first-instance] = ''|[qn][1] + 1|[qn][2] + 1|[qn][last-instance] + 1|[qn][first-instance] + 1|[qn][first-instance] = 7|[qn] + 1|[qn] = ''
[current-instance]|[current-instance] = 1|[current-instance] = ''|[previous-instance]|[previous-instance] = ''|[previous-instance] = 1|[next-instance]|[next-instance] = ''|[next-instance] = 2|[first-instance]|[first-instance] = 1|[first-instance] = ''|[last-instance]|[last-instance] = 1|[last-instance] = 3|[last-instance] = ''|[previous-instance] + 1|[first-instance] + [last-instance]
[form-url:main]|[form-url:rep]|[form-url:rep2]|[form-url:late]|[form-url:rep] <> ''|[form-url:main] <> ''|[a][1]|[a][2]|[a][last-instance]|[a][first-instance]|[a][current-instance]|[a][previous-instance]|[a][next-instance]|[s][1] = 'abc'|[blank][1] = ''
""".replace("\n", "|").split("|")
CLASSIC_EXPRESSIONS = [item.strip() for item in CLASSIC_EXPRESSIONS if item.strip()]
CLASSIC_CALCTEXTS = ["if([a] > 3, 'big', 'small')", "[a] + 1", "concat([s], '-', [a])", "[event-number]", "[event-name]", "[event-label]", "[arm-number]", "[arm-name]", "[first-event-name]", "[previous-event-name]", "[next-event-name]", "[last-event-name]",
                     "[record-name]", "[record-dag-name]", "[is-form]", "[instrument-name]", "[form-url:main]", "[form-url:rep]", "[rv][1]", "[rv][last-instance]", "[rv][first-instance]", "[rn][3]", "[rn][last-instance] + 1", "[qv][last-instance]", "[qn][first-instance]", "[last-instance]", "[first-instance]", "[previous-instance]", "[next-instance]", "[current-instance]"]
CLASSIC_TEXTS = ["abc", "[a]", "ID-[s]", "[a][b]", "[event_1_arm_1][a]", "[event-name]", "[event-number]", "[event-label]", "[record-name]", "[cb(1)]", "[nothere]", "[rv][2]", "[rv][1]", "[rv][3]", "[rv][last-instance]", "[rv][first-instance]", "[rv]", "[qv][1]", "[qv]", "[a][1]", "[a][2]", "[current-instance]", "[previous-instance]", "[next-instance]", "[first-instance]", "[last-instance]", "[lv]", "[ln]", "[s]-[lv]", ""]
CLASSIC_IF = {"main": ["[a] = 5", "[a] > [b]", "[blank] = ''", "[s] = 'abc'", "[cb(1)] = 1", "[event-name] = 'event_1_arm_1'", "[event-number] = 1", "[rv][2] = 'y'", "[rv][last-instance] = 'y'", "[a]"],
              "rep": ["[rv] = 'x'", "[current-instance] = 3", "[rn][previous-instance] = 10", "[rcb(1)] = '1'", "[a] = 5", "[rv][last-instance] = 'y'"],
              "rep2": ["[qv] = 'q'", "[current-instance] = 1", "[qn][previous-instance] = 7"]}
CLASSIC_REPEATING_CALCS = {"rep": ["[rn] * 2", "[rn] + [rn][previous-instance]", "[a] + [rn]", "if([rcb(1)] = 1, 1, 0)", "[rn][last-instance] - [rn]", "[rn][first-instance] * 2", "sum([rn], [rn][next-instance])", "[current-instance] * 10", "[rn] / [rn][previous-instance]", "[previous-instance]", "[next-instance]", "[first-instance]", "[last-instance]"],
                           "rep2": ["[qn] * 2", "[qn] + [qn][previous-instance]", "[a] + [qn]", "[qn][first-instance]", "[qn][last-instance]", "[current-instance] * 10", "[previous-instance]", "[next-instance]", "[first-instance]", "[last-instance]"]}

CLASSIC_REPEATING_CALCTEXTS = {"rep": ["[form-url:rep]", "[form-url:main]"]}


def classic_probes():
    result = []
    events = [CLASSIC_EVENT]
    for index, logic in enumerate(CLASSIC_EXPRESSIONS):
        result.append({"id": "e%d" % index, "field": "pr_%d" % index, "kind": "branching", "form": "pr", "logic": logic, "events": events})
        result.append({"id": "c%d" % index, "field": "pc_%d" % index, "kind": "calc", "form": "pr", "logic": logic, "events": events})
    for index, logic in enumerate(CLASSIC_CALCTEXTS):
        result.append({"id": "t%d" % index, "field": "pt_%d" % index, "kind": "calctext", "form": "pr", "logic": logic, "events": events})
    for form in ("main", "late", "rep", "rep2"):   # the form already has data in some records and not in others; rep and rep2 have instances
        for index, text in enumerate(CLASSIC_TEXTS):
            result.append({"id": "df_%s_%d" % (form, index), "field": "pdf_%s_%d" % (form, index), "kind": "default", "form": form, "logic": text, "events": events})
            result.append({"id": "sv_%s_%d" % (form, index), "field": "psv_%s_%d" % (form, index), "kind": "setvalue", "form": form, "logic": text, "events": events})
    for index, annotation in enumerate(TAGRAW_ANNOTATIONS):
        result.append({"id": "tg%d" % index, "field": "ptg_%d" % index, "kind": "tagraw", "form": "main", "logic": annotation, "events": events})
        result.append({"id": "tr%d" % index, "field": "ptr_%d" % index, "kind": "tagraw", "form": "rep", "logic": annotation, "events": events})
    for form in ("main", "late", "rep", "rep2"):
        result.append({"id": "g_%s" % form, "field": "form:" + form, "kind": "fdl", "form": form, "logic": "", "events": events})
    for form, logics in CLASSIC_REPEATING_CALCS.items():
        for index, logic in enumerate(logics):
            result.append({"id": "cr%s%d" % (form, index), "field": "pcr_%s_%d" % (form, index), "kind": "calc", "form": form, "logic": logic, "events": events})
    for form, logics in CLASSIC_REPEATING_CALCTEXTS.items():
        for index, logic in enumerate(logics):
            result.append({"id": "ctr%s%d" % (form, index), "field": "pctr_%s_%d" % (form, index), "kind": "calctext", "form": form, "logic": logic, "events": events})
    for form, logics in CLASSIC_IF.items():
        for index, logic in enumerate(logics):
            result.append({"id": "f%s%d" % (form, index), "field": "pf_%s_%d" % (form, index), "kind": "if", "form": form, "logic": logic, "events": events})
    for form in ("rep", "rep2", "late"):   # branching on the instance pages (and a form with no data), the same expressions as the main page
        for index, logic in enumerate(CLASSIC_EXPRESSIONS):
            result.append({"id": "b%s_%d" % (form, index), "field": "pb_%s_%d" % (form, index), "kind": "branching", "form": form, "logic": logic, "events": events})
    return result

# --- the third project: longitudinal (two events), nothing repeating at all: `build norepeat` / `merge norepeat` -----------------------------
# DataEntry::getBranchingFields only strips "][current-instance]" when the project has repeating forms or events; what does a page do with
# [a][current-instance] here?

NOREPEAT_EVENTS = [("baseline_arm_1", "Baseline", "1", "Arm 1", False, ["demo", "pr"]), ("followup_arm_1", "Followup", "1", "Arm 1", False, ["demo", "pr"])]
NOREPEAT_DEMO = [("record_id", "text", "", None), ("a", "text", "number", None), ("b", "text", "number", None)]
NOREPEAT_RECORDS = [
    {"name": "n1", "events": {"baseline_arm_1": {"a": "5", "b": "0"}, "followup_arm_1": {"a": "7"}}, "repeat": {}},
    {"name": "n2", "events": {}, "repeat": {}},   # nothing but the id
]
NOREPEAT_EXPRESSIONS = ["[a][current-instance] = ''", "[a][current-instance] = 5", "[a] = 5", "[a][current-instance]", "[a][current-instance] + 1", "[a]", "[a][current-instance] = [a]", "[baseline_arm_1][a][current-instance] = 5", "[followup_arm_1][a][current-instance] = 7", "[current-instance]", "[current-instance] = ''"]


def norepeat_probes():
    result = []
    events = [name for name, *_rest in NOREPEAT_EVENTS]
    for index, logic in enumerate(NOREPEAT_EXPRESSIONS):
        result.append({"id": "e%d" % index, "field": "pr_%d" % index, "kind": "branching", "form": "pr", "logic": logic, "events": events})
        result.append({"id": "c%d" % index, "field": "pc_%d" % index, "kind": "calc", "form": "pr", "logic": logic, "events": events})
    return result


def use_norepeat():
    """Switch every table above to the third project (the functions read these globals when called)."""
    global NOREPEAT, EVENTS, REPEATING_INSTRUMENTS, FORMS, FORM_DEFINITIONS, RECORDS, FDL_RULES
    NOREPEAT = True
    EVENTS = NOREPEAT_EVENTS
    REPEATING_INSTRUMENTS = []
    FORMS = ["demo", "pr"]
    FORM_DEFINITIONS = [("demo", NOREPEAT_DEMO)]
    RECORDS = NOREPEAT_RECORDS
    FDL_RULES = []


# --- the fourth project: longitudinal, no repeating event, one repeating form `rp` used in two events: `build crossevent` / `merge crossevent` ---
# Records::getData adds a blank instance 1 for a repeating form (the "placeholder") only when $hasRepeatedInstances is set: at the start for a
# project with a repeating event (not here), else once a row of a repeated instance has been read. Does a form with saved instances only in
# the other event count? Record x1 saved instances of rp in baseline only; x2 has none anywhere (the control).

CROSS_EVENTS = [("baseline_arm_1", "Baseline", "1", "Arm 1", False, ["demo", "rp"]), ("followup_arm_1", "Followup", "1", "Arm 1", False, ["demo", "rp"])]
CROSS_DEMO = [("record_id", "text", "", None), ("a", "text", "number", None)]
CROSS_RP = [("rq", "text", "", None), ("rqn", "text", "number", None)]
CROSS_RECORDS = [
    {"name": "x1", "events": {"baseline_arm_1": {"a": "5"}}, "repeat": {"baseline_arm_1": {"rp": {"1": {"rq": "b1", "rqn": "4"}, "2": {"rq": "b2"}}}}},
    {"name": "x2", "events": {}, "repeat": {}},
]
CROSS_RP_PROBES = ["[rq][1]", "[rq][1] = ''", "[rq]", "[rq] = ''", "[rq][last-instance] = ''", "[rqn][1] + 1", "[baseline_arm_1][rq][1]", "[baseline_arm_1][rq][1] = ''", "[followup_arm_1][rq][1]", "[followup_arm_1][rq][1] = ''", "[followup_arm_1][rq] = ''", "[followup_arm_1][rq][last-instance] = ''"]
CROSS_DEMO_PROBES = ["[baseline_arm_1][rq][1]", "[baseline_arm_1][rq][1] = ''", "[followup_arm_1][rq][1]", "[followup_arm_1][rq][1] = ''", "[followup_arm_1][rq]", "[followup_arm_1][rq] = ''", "[followup_arm_1][rq][last-instance] = ''", "[followup_arm_1][rqn][1] + 1"]


def cross_probes():
    result = []
    events = [name for name, *_rest in CROSS_EVENTS]
    for index, logic in enumerate(CROSS_RP_PROBES):
        result.append({"id": "p%d" % index, "field": "pp_%d" % index, "kind": "branching", "form": "rp", "logic": logic, "events": events})
    for index, logic in enumerate(CROSS_DEMO_PROBES):
        result.append({"id": "q%d" % index, "field": "pq_%d" % index, "kind": "branching", "form": "demo", "logic": logic, "events": events})
    return result


def use_crossevent():
    """Switch every table above to the fourth project (the functions read these globals when called)."""
    global CROSS, EVENTS, REPEATING_INSTRUMENTS, FORMS, FORM_DEFINITIONS, RECORDS, FDL_RULES
    CROSS = True
    EVENTS = CROSS_EVENTS
    REPEATING_INSTRUMENTS = [("rp", "baseline_arm_1"), ("rp", "followup_arm_1")]
    FORMS = ["demo", "rp"]
    FORM_DEFINITIONS = [("demo", CROSS_DEMO), ("rp", CROSS_RP)]
    RECORDS = CROSS_RECORDS
    FDL_RULES = []


def use_classic():
    """Switch every table above to the classic project (the functions read these globals when called)."""
    global CLASSIC, EVENTS, REPEATING_INSTRUMENTS, FORMS, FORM_DEFINITIONS, RECORDS, FDL_RULES
    CLASSIC = True
    EVENTS = []
    REPEATING_INSTRUMENTS = [("rep", CLASSIC_EVENT), ("rep2", CLASSIC_EVENT)]
    FORMS = list(CLASSIC_FORMS)
    FORM_DEFINITIONS = [("main", CLASSIC_MAIN), ("rep", CLASSIC_REP), ("rep2", CLASSIC_REP2), ("late", CLASSIC_LATE)]
    RECORDS = CLASSIC_RECORDS
    FDL_RULES = CLASSIC_FDL_RULES


def variant():
    return "crossevent" if CROSS else "norepeat" if NOREPEAT else ("classic" if CLASSIC else "")


def build():
    os.makedirs(os.path.join(here, "out"), exist_ok=True)
    name = VARIANTS[variant()]["fixture"]
    spec = VARIANTS[variant()]["stem"] + "_spec"
    open(os.path.join(here, "fixtures", name + ".xml"), "w", encoding="utf-8").write(odm())
    # what probe.php needs to know about which forms repeat (spec keys; its defaults are the first project's)
    repeating = {"classic": {"firstEvent": CLASSIC_EVENT, "repeatingForms": ["rep", "rep2"], "repeatInstruments": ["rep", "rep2"], "repeatingEventForms": []},
                 "crossevent": {"firstEvent": "baseline_arm_1", "repeatingForms": ["rp"], "repeatInstruments": ["rp"], "repeatingEventForms": []},
                 "norepeat": {"firstEvent": "baseline_arm_1", "repeatingForms": [], "repeatInstruments": [], "repeatingEventForms": []},
                 "": {"firstEvent": "baseline_arm_1", "repeatingForms": ["rep", "vis"], "repeatInstruments": ["rep"], "repeatingEventForms": ["vis"]}}[variant()]
    dag_records = {"classic": ["c4"], "norepeat": [], "crossevent": [], "": ["r6"]}[variant()]
    json.dump({"today": TODAY, "records": RECORDS, "probes": probes(), "fdl": [{"logic": l, "form": f, "events": e} for l, f, e in FDL_RULES],
               "dag": {"name": "Group A", "records": dag_records},   # one record in a data access group (the others are in none)
               **repeating},
              open(os.path.join(here, "out", spec + ".json"), "w"))
    print("wrote fixtures/%s.xml and out/%s.json:" % (name, spec), len(probes()), "probes")


def merge():
    prefix = VARIANTS[variant()]["stem"]
    spec = json.load(open(os.path.join(here, "out", prefix + "_spec.json")))
    oracle = json.load(open(os.path.join(here, "out", prefix + "_oracle.json")))
    if not (NOREPEAT or CROSS):   # the third and fourth project has no form display logic, so no "keep" run
        keep = json.load(open(os.path.join(here, "out", prefix + "_oracle_keep.json")))   # the same probes with "keep forms that have data" on
        oracle["results"] += [row for row in keep["results"] if row["probe"].startswith("g_")]
    # tag probes (the value the drawn form puts in a field for a whole annotation) are another file: they are not a field's own logic
    tag_ids = {probe["id"] for probe in spec["probes"] if probe["kind"] == "tagraw"}
    tests = os.path.join(here, "..", "python", "tests")
    if not (NOREPEAT or CROSS):
        tag_target = os.path.join(tests, "redcap_classic_action_tag_vectors.json" if CLASSIC else "redcap_action_tag_vectors.json")
        json.dump({"redcap": "16.0.56", "today": TODAY, "project": parsed(), "records": RECORDS, "probes": [p for p in spec["probes"] if p["id"] in tag_ids],
                   "results": [row for row in oracle["results"] if row["probe"] in tag_ids]}, open(tag_target, "w"), indent=None, separators=(",", ":"))
        print("wrote", os.path.relpath(tag_target), len(tag_ids), "tag probes")
    target = os.path.join(tests, VARIANTS[variant()]["server"])
    results = [row for row in oracle["results"] if row["probe"] not in tag_ids]
    # facts REDCap's storage shows (probe.php: what redcap_metadata holds for fields with and without an annotation)
    json.dump({"redcap": "16.0.56", "today": TODAY, "dag": spec["dag"], "facts": oracle.get("facts", {}), "project": parsed(), "records": RECORDS, "probes": [p for p in spec["probes"] if p["id"] not in tag_ids], "results": results},
              open(target, "w"), indent=None, separators=(",", ":"))
    print("wrote", os.path.relpath(target), len(results), "results")


if __name__ == "__main__":
    {"classic": use_classic, "norepeat": use_norepeat, "crossevent": use_crossevent, "": lambda: None}[variant_in(sys.argv[2:])]()
    {"build": build, "merge": merge}[sys.argv[1]]()
