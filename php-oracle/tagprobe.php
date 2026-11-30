<?php
// Does REDCap hide a field with this annotation on a form / a survey? (Form::hasHiddenOrHiddenFormActionTag / hasHiddenOrHiddenSurveyActionTag)
require __DIR__.'/boot.php';
$cases = json_decode(file_get_contents($argv[1] ?? '/out/tag_cases.json'), true);
$out = [];
foreach ($cases as $text) $out[] = ['text' => $text, 'form' => Form::hasHiddenOrHiddenFormActionTag($text), 'survey' => Form::hasHiddenOrHiddenSurveyActionTag($text), 'pdf' => Form::hasHiddenPdfActionTag($text)];
file_put_contents($argv[2] ?? '/out/tag_oracle.json', json_encode($out));
echo count($out), " annotations\n";
