<?php
// Evaluate out/cases.json with REDCap itself.   usage: oracle.php <odm path inside the container> [cases.json] [oracle.json]
// Seeds the project through REDCap's own ODM import, saves each case's values as a record with Records::saveData, and evaluates
// with REDCap::evaluateLogic (event prefixing, instance handling and smart variables are all REDCap's own).
require __DIR__.'/boot.php';
$base = '/redcap/redcap_v16.0.56/UnitTests';
foreach (glob("$base/Utility/*.php") as $f) require_once $f;
require_once "$base/Helpers/ProjectImportHelper.php";
[$self, $odm] = $argv;
$casesFile = $argv[2] ?? '/out/cases.json';
$resultFile = $argv[3] ?? '/out/oracle.json';

$existing = db_result(db_query("select min(project_id) from redcap_projects"), 0);
$pid = $existing ? (int)$existing : ProjectImportHelper::createProjectWithOdm($odm, 'oracle');
define('PROJECT_ID', $pid);
if (!defined('USERID')) define('USERID', 'unit-test-user');
$Proj = new Project($pid, true);
$GLOBALS['Proj'] = $Proj; $GLOBALS['table_pk'] = $Proj->table_pk; $GLOBALS['status'] = 0; $GLOBALS['draft_mode'] = 0;
$GLOBALS['missingDataCodes'] = parseEnum($Proj->project['missing_data_codes'] ?? '');   // what REDCap's project initialisation sets
$GLOBALS['project_encoding'] = $Proj->project['project_encoding'] ?? null;
$eventIds = array_flip($Proj->getUniqueEventNames());   // unique name => event_id
$pk = $Proj->table_pk;

$errorCount = fn() => (int)db_result(db_query("select count(*) from redcap_error_log"), 0);
$input = json_decode(file_get_contents($casesFile), true);
$out = [];
$started = microtime(true);
foreach ($input['cases'] as $case) {
    $record = 'c' . $case['id'];
    $data = [$record => []];
    // REDCap's array format: plain events at the top, repeating events / forms under repeat_instances (instance 1 here)
    $place = function (string $variable, int $eventId, $value) use (&$data, $record, $Proj) {
        $form = $Proj->metadata[$variable]['form_name'];
        if ($Proj->isRepeatingEvent($eventId))           $data[$record]['repeat_instances'][$eventId][''][1][$variable] = $value;
        elseif ($Proj->isRepeatingForm($eventId, $form)) $data[$record]['repeat_instances'][$eventId][$form][1][$variable] = $value;
        else                                             $data[$record][$eventId][$variable] = $value;
    };
    $firstPlain = null;
    foreach ($eventIds as $name => $eventId) if (!$Proj->isRepeatingEvent($eventId)) { $firstPlain = $eventId; break; }
    $data[$record][$firstPlain ?? array_key_first($Proj->getUniqueEventNames())][$pk] = $record;
    foreach ($case['values'] as $event => $fields) {
        foreach ($fields as $variable => $value) {
            if ($variable === $pk) continue;
            if ($Proj->isCheckbox($variable)) {
                $boxes = [];
                foreach ($value as $code) $boxes[$code] = '1';
                if ($boxes) $place($variable, $eventIds[$event], $boxes);
            } elseif ($value !== '') {
                $place($variable, $eventIds[$event], $value);
            }
        }
    }
    $saved = Records::saveData(['project_id'=>$pid, 'dataFormat'=>'array', 'data'=>$data, 'overwriteBehavior'=>'overwrite', 'commitData'=>true, 'skipCalcFields'=>false, 'performAutoCalc'=>false, 'skipFileUploadFields'=>true]);
    // Read the record back: REDCap can drop a value it does not accept without saying so. Such a case proves nothing.
    $stored = Records::getData(['project_id'=>$pid, 'records'=>[$record], 'returnEmptyEvents'=>true, 'decimalCharacter'=>'.']);
    $notStored = [];
    foreach ($case['values'] as $event => $fields) foreach ($fields as $variable => $value) {
        if ($variable === $pk || $value === '' || $value === []) continue;
        $eventId = $eventIds[$event];
        $got = $stored[$record][$eventId][$variable] ?? $stored[$record]['repeat_instances'][$eventId][''][1][$variable]
            ?? $stored[$record]['repeat_instances'][$eventId][$Proj->metadata[$variable]['form_name']][1][$variable] ?? null;
        if (is_array($value)) { $expect = array_fill_keys($value, '1'); $got = is_array($got) ? array_filter($got, fn($v) => $v === '1' || $v === 1) : []; ksort($expect); ksort($got); if ($got != $expect) $notStored[] = $variable; }
        elseif ((string)$got !== (string)$value) $notStored[] = $variable;
    }
    $before = $errorCount();
    try {
        $form = $Proj->metadata[$case['field']]['form_name'];
        $repeatInstrument = $Proj->isRepeatingForm($eventIds[$case['event']], $form) ? $form : '';   // evaluated inside the field's own instance, as a form would
        $result = REDCap::evaluateLogic($case['logic'], $pid, $record, $case['event'], 1, $repeatInstrument, $form, null, true, true);
        // REDCap's own notion of "true" (how branching logic is judged), alongside the raw value
        $truth = $case['kind'] === 'branching' ? REDCap::evaluateLogic($case['logic'], $pid, $record, $case['event'], 1, $repeatInstrument, $form, null, false, true) : null;
        // Calculated fields: REDCap's own calculation path (what saving a form runs), not raw logic evaluation
        $calcValue = null;
        if ($case['kind'] === 'calc') {
            $calcs = Calculate::calculateMultipleFields([$record], [$case['field']], false, $eventIds[$case['event']], null, $Proj);
            array_walk_recursive($calcs, function ($value, $key) use (&$calcValue) { if ($key === 'calc') $calcValue = $value; });
        }
        $threw = null;
    } catch (Throwable $e) { $result = null; $truth = null; $threw = $e->getMessage(); }
    $out[] = ['id' => $case['id'], 'result' => $result, 'type' => get_debug_type($result), 'truth' => $truth, 'calcValue' => $calcValue, 'errors' => $errorCount() - $before,
              'threw' => $threw, 'saveErrors' => $saved['errors'] ?? [], 'notStored' => $notStored, 'warnings' => $saved['warnings'] ?? [], 'idsOK' => $saved['item_count'] ?? null];
}
file_put_contents($resultFile, json_encode(['seconds' => round(microtime(true) - $started, 1), 'results' => $out], JSON_INVALID_UTF8_SUBSTITUTE | JSON_PARTIAL_OUTPUT_ON_ERROR));
echo count($out), " evaluated in ", round(microtime(true) - $started, 1), "s\n";
