#!/usr/bin/env python3
"""Generate a small ODM project for trying logic conditions by hand against REDCap (not used by the vector replays).
One form 'f' in three events of one arm; text fields a b x s blank sp d1 d2; checkbox cb(1..3)."""
events = [("Baseline", "baseline_arm_1"), ("Followup", "followup_arm_1"), ("12 Months", "12_months_arm_1")]
texts = ["record_id", "a", "b", "x", "s", "blank", "sp", "d1", "d2"]
out = ['<?xml version="1.0" encoding="UTF-8" ?>',
 '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:ds="http://www.w3.org/2000/09/xmldsig#" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:redcap="https://projectredcap.org" ODMVersion="1.3.1" FileOID="000-00-0000" FileType="Snapshot" Description="Oracle" AsOfDateTime="2026-01-01T00:00:00" CreationDateTime="2026-01-01T00:00:00" SourceSystem="REDCap" SourceSystemVersion="16.0.56">',
 '<Study OID="Project.ORACLE"><GlobalVariables><StudyName>Oracle</StudyName><StudyDescription>Oracle</StudyDescription><ProtocolName>Oracle</ProtocolName></GlobalVariables>',
 '<MetaDataVersion OID="Metadata.ORACLE" Name="Oracle" redcap:RecordIdField="record_id"><Protocol>']
for i, (_n, u) in enumerate(events, 1):
    out.append(f'<StudyEventRef StudyEventOID="Event.{u}" OrderNumber="{i}" Mandatory="No"/>')
out.append('</Protocol>')
for i, (n, u) in enumerate(events):
    out.append(f'<StudyEventDef OID="Event.{u}" Name="{n}" Type="Common" Repeating="No" redcap:EventName="{n}" redcap:UniqueEventName="{u}" redcap:ArmNum="1" redcap:ArmName="Arm 1" redcap:DayOffset="{i*30}" redcap:OffsetMin="0" redcap:OffsetMax="0"><FormRef FormOID="Form.f" OrderNumber="1" Mandatory="No" redcap:FormName="f"/></StudyEventDef>')
out.append('<FormDef OID="Form.f" Name="F" Repeating="No" redcap:FormName="f"><ItemGroupRef ItemGroupOID="f.record_id" Mandatory="No"/></FormDef>')
out.append('<ItemGroupDef OID="f.record_id" Name="F" Repeating="No">')
for v in texts + ["cb"]:
    out.append(f'<ItemRef ItemOID="{v}" Mandatory="No" redcap:Variable="{v}"/>')
out.append('</ItemGroupDef>')
for v in texts:
    out.append(f'<ItemDef OID="{v}" Name="{v}" DataType="text" Length="999" redcap:Variable="{v}" redcap:FieldType="text"><Question><TranslatedText>{v}</TranslatedText></Question></ItemDef>')
out.append('<ItemDef OID="cb" Name="cb" DataType="text" Length="1" redcap:Variable="cb" redcap:FieldType="checkbox"><Question><TranslatedText>cb</TranslatedText></Question><CodeListRef CodeListOID="cb.choices"/></ItemDef>')
out.append('<CodeList OID="cb.choices" Name="cb" DataType="text">' + ''.join(f'<CodeListItem CodedValue="{c}"><Decode><TranslatedText>Option {c}</TranslatedText></Decode></CodeListItem>' for c in (1, 2, 3)) + '</CodeList>')
out.append('</MetaDataVersion></Study></ODM>')
open('fixtures/oracle_conditions.xml', 'w').write('\n'.join(out) + '\n')
