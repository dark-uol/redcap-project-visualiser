<?php
// Evaluate the synthetic probes (out/synth_spec.json) with REDCap itself.   usage: probe.php <odm path in the container> [spec] [out]
// A new project is imported each run; records are saved with Records::saveData and read back; every probe is evaluated per record,
// event and (for a repeating form or event) instance with REDCap::evaluateLogic, as REDCap evaluates a field's branching logic.
// Calculated probes go through Calculate::calculateMultipleFields. Nothing here depends on a real project.
require __DIR__.'/boot.php';
$base = '/redcap/redcap_v16.0.56/UnitTests';
foreach (glob("$base/Utility/*.php") as $f) require_once $f;
require_once "$base/Helpers/ProjectImportHelper.php";
$odm = $argv[1];
$specFile = $argv[2] ?? '/out/synth_spec.json';
$resultFile = $argv[3] ?? '/out/synth_oracle.json';

$pid = ProjectImportHelper::createProjectWithOdm($odm, 'synthetic');
define('PROJECT_ID', $pid);
$keepFilled = ($argv[4] ?? '') === 'keep';
db_query('update redcap_projects set hide_filled_forms = ' . ($keepFilled ? 0 : 1) . ' where project_id = ' . (int)$pid);   // "keep forms that have data" on or off
if (!defined('USERID')) define('USERID', 'unit-test-user');
$Proj = new Project($pid, true);
$GLOBALS['Proj'] = $Proj; $GLOBALS['table_pk'] = $Proj->table_pk; $GLOBALS['status'] = 0; $GLOBALS['draft_mode'] = 0;
$GLOBALS['missingDataCodes'] = parseEnum($Proj->project['missing_data_codes'] ?? '');   // what REDCap's project initialisation sets
$GLOBALS['project_encoding'] = $Proj->project['project_encoding'] ?? null;
$eventIds = array_flip($Proj->getUniqueEventNames());
$pk = $Proj->table_pk;
$spec = json_decode(file_get_contents($specFile), true);

// facts about how REDCap stores the project (not per probe): is the annotation of a field with none NULL or ''? (Records::formHasData skips fields whose misc is NULL)
$facts = ['misc' => [], 'misc_counts' => ['null' => 0, 'empty_string' => 0, 'text' => 0]];
$metadataQuery = db_query("select field_name, misc is null as is_null, misc = '' as is_empty, left(misc, 40) as misc_start from redcap_metadata where project_id = $pid order by field_order");
while ($metadataRow = db_fetch_assoc($metadataQuery)) {
    $kind = $metadataRow['is_null'] ? 'null' : ($metadataRow['is_empty'] ? 'empty_string' : 'text');
    $facts['misc_counts'][$kind]++;
    if (in_array($metadataRow['field_name'], ['record_id', 'a', 's', 'rv', 'pt_0', 't0', 'ppdf_0', 'pdf_0', 'pf_pr_0', 'pc_0', 'pr_0'], true) || $kind === 'text' && count($facts['misc']) < 12)
        $facts['misc'][$metadataRow['field_name']] = ['misc_is_null' => (bool)$metadataRow['is_null'], 'misc_is_empty_string' => (bool)$metadataRow['is_empty'], 'misc_start' => $metadataRow['misc_start']];
}
$boxes = fn(array $codes) => array_fill_keys($codes, '1');
// which forms repeat (spec keys; the defaults are the first synthetic project's): repeating forms, repeating instruments, forms whose instances belong to a repeating event
$firstEvent = $spec['firstEvent'] ?? 'baseline_arm_1';
$repeatingForms = $spec['repeatingForms'] ?? ['rep', 'vis'];
$repeatInstruments = $spec['repeatInstruments'] ?? ['rep'];
$repeatingEventForms = $spec['repeatingEventForms'] ?? ['vis'];
$problems = [];
foreach ($spec['records'] as $record) {
    $name = $record['name'];
    $data = [$name => [$eventIds[$firstEvent] => [$pk => $name]]];
    foreach ($record['events'] as $event => $values) {
        foreach ($values as $variable => $value) {
            if ($Proj->isCheckbox($variable)) { if ($value) $data[$name][$eventIds[$event]][$variable] = $boxes($value); }
            elseif ($value !== '') $data[$name][$eventIds[$event]][$variable] = $value;
        }
    }
    foreach ($record['repeat'] as $event => $forms) {
        foreach ($forms as $form => $instances) {
            foreach ($instances as $instance => $values) {
                foreach ($values as $variable => $value) {
                    if ($Proj->isCheckbox($variable)) { if ($value) $data[$name]['repeat_instances'][$eventIds[$event]][$form][$instance][$variable] = $boxes($value); }
                    elseif ($value !== '') $data[$name]['repeat_instances'][$eventIds[$event]][$form][$instance][$variable] = $value;
                }
            }
        }
    }
    $saved = Records::saveData(['project_id'=>$pid, 'dataFormat'=>'array', 'data'=>$data, 'overwriteBehavior'=>'overwrite', 'commitData'=>true, 'skipCalcFields'=>true, 'performAutoCalc'=>false]);
    if (!empty($saved['errors'])) $problems[] = [$name, $saved['errors']];
}

// a data access group, and the records in it (spec "dag"): [record-dag-name] and friends
if (!empty($spec['dag'])) {
    db_query("insert into redcap_data_access_groups (project_id, group_name) values ($pid, '".db_escape($spec['dag']['name'])."')");
    $groupId = db_insert_id();
    foreach ($spec['dag']['records'] as $dagRecord) {
        db_query("insert into ".Records::getDataTable($pid)." (project_id, event_id, record, field_name, value) values ($pid, ".(int)$eventIds[$firstEvent].", '".db_escape($dagRecord)."', '__GROUPID__', '$groupId')");
        db_query("update redcap_record_list set dag_id = $groupId where project_id = $pid and record = '".db_escape($dagRecord)."'");
    }
    $Proj = new Project($pid, true); $GLOBALS['Proj'] = $Proj;
}
$plain = function ($value) { if (is_float($value) && is_nan($value)) return '__NAN__'; if (is_float($value) && is_infinite($value)) return $value > 0 ? '__INF__' : '__-INF__'; return $value; };
// read every record back: REDCap drops a value it does not accept without saying so
foreach ($spec['records'] as $record) {
    $stored = Records::getData(['project_id'=>$pid, 'records'=>[$record['name']], 'returnEmptyEvents'=>true, 'decimalCharacter'=>'.']);
    foreach ($record['events'] as $event => $values) foreach ($values as $variable => $value) {
        if ($value === '' || $value === []) continue;
        $got = $stored[$record['name']][$eventIds[$event]][$variable] ?? null;
        if (is_array($value)) { $got = is_array($got) ? array_keys(array_filter($got, fn($v) => (string)$v === '1')) : []; sort($got); $want = $value; sort($want); if ($got != $want) $problems[] = ['not stored', $record['name'], $event, $variable]; }
        elseif ((string)$got !== str_replace(',', '.', (string)$value)) $problems[] = ['not stored', $record['name'], $event, $variable, $got];
    }
}
// form display logic rules, stored as REDCap stores them
foreach ($spec['fdl'] as $rule) {
    db_query("insert into redcap_form_display_logic_conditions (project_id, control_condition, apply_to_data_entry) values ($pid, '".db_escape($rule['logic'])."', 1)");
    $controlId = db_insert_id();
    foreach ($rule['events'] as $event) db_query("insert into redcap_form_display_logic_targets (control_id, form_name, event_id) values ($controlId, '".db_escape($rule['form'])."', ".(int)$eventIds[$event].")");
}
if (!defined('PAGE')) define('PAGE', 'DataEntry/index.php');
$errorCount = fn() => (int)db_result(db_query("select count(*) from redcap_error_log"), 0);
$instancesOf = function (array $record, string $event, string $form) use ($repeatingEventForms): array {
    return array_map('intval', array_keys($record['repeat'][$event][in_array($form, $repeatingEventForms) ? '' : $form] ?? []));
};

// all calculated fields (type calc, @CALCTEXT, @CALCDATE), as Calculate::calculateMultipleFields recognises them
$allCalcFields = [];
foreach ($Proj->getMetadata() as $calcFieldName => $calcFieldMeta) {
    if ($calcFieldMeta['element_type'] == 'calc' || Calculate::isCalcDateField($calcFieldMeta['misc']) || Calculate::isCalcTextField($calcFieldMeta['misc'])) $allCalcFields[] = $calcFieldName;
}
$calcCache = [];
$results = [];
foreach ($spec['records'] as $record) {
    $name = $record['name'];
    foreach ($spec['probes'] as $probe) {
        foreach ($probe['events'] as $event) {
            $eventId = $eventIds[$event];
            $repeats = in_array($probe['form'], $repeatingForms);
            $numbers = $repeats ? ($instancesOf($record, $event, $probe['form']) ?: [1]) : [null];   // instance 1 is always there, blank when nothing was saved
            foreach ($numbers as $instance) {
                $before = $errorCount();
                $row = ['keep_filled' => $keepFilled, 'probe' => $probe['id'], 'record' => $name, 'event' => $event, 'instance' => $instance, 'truth' => null, 'value' => null, 'type' => null, 'threw' => null];
                try {
                    $repeatInstrument = in_array($probe['form'], $repeatInstruments) ? $probe['form'] : '';
                    if ($probe['kind'] === 'fdl') {   // is the form available (form display logic)?
                        $state = FormDisplayLogic::getEventFormsState($pid, $name, $eventId, $instance ?? 1);
                        $row['truth'] = (bool)$state[$name][$eventId][$probe['form']]; $row['value'] = $row['truth']; $row['type'] = 'bool';
                    } elseif ($probe['kind'] === 'branching') {
                        $raw = REDCap::evaluateLogic($probe['logic'], $pid, $name, $event, $instance ?? 1, $repeatInstrument, $probe['form'], null, true, true);
                        $row['type'] = get_debug_type($raw);
                        $row['value'] = $plain($raw);
                        $row['truth'] = REDCap::evaluateLogic($probe['logic'], $pid, $name, $event, $instance ?? 1, $repeatInstrument, $probe['form'], null, false, true);
                    } elseif ($probe['kind'] === 'default' || $probe['kind'] === 'setvalue') {   // the value the drawn form puts in the field (DataEntry::renderFormRow)
                        $_GET = ['id' => $name, 'event_id' => $eventId, 'page' => $probe['form'], 'instance' => $instance ?? 1];
                        $GLOBALS['hidden_edit'] = 1;
                        $piped = Piping::replaceVariablesInLabel($probe['logic'], $name, $eventId, $instance ?? 1, array(), false, null, false, "", 1, false, false, $probe['form'], null, true);
                        $hasData = Records::formHasData($name, $probe['form'], $eventId, $instance ?? 1);
                        if ($probe['kind'] === 'default') $rendered = ($piped != '' && $hasData === false) ? br2nl($piped) : '';   // only when the form has not been saved
                        else $rendered = br2nl($piped);                                                                              // @SETVALUE always
                        $row['value'] = $rendered; $row['type'] = 'string'; $row['truth'] = (bool)$hasData;
                    } elseif ($probe['kind'] === 'tagraw') {   // a whole annotation: the value DataEntry::renderFormRow puts in a field (@DEFAULT, then @SETVALUE/@PREFILL), the field being blank and editable
                        $_GET = ['id' => $name, 'event_id' => $eventId, 'page' => $probe['form'], 'instance' => $instance ?? 1];
                        $GLOBALS['hidden_edit'] = 1;
                        $annotation = $probe['logic'];
                        // DataEntry::renderForm resolves @IF first, with the page's form and instance, then reads the tags of what is left
                        if (strpos($annotation, "@IF") !== false) $annotation = Form::replaceIfActionTag($annotation, $pid, $name, $eventId, $probe['form'], $instance ?? 1);
                        $row['resolved'] = $annotation;
                        preg_match_all(Form::getActionTagMatchRegex(), $annotation, $tagMatches);   // as DataEntry::renderForm collects action_tag_class
                        $tags = $tagMatches[1] ?? [];
                        $pipe = fn($text) => Piping::replaceVariablesInLabel($text, $name, $eventId, $instance ?? 1, array(), false, null, false, "", 1, false, false, $probe['form'], null, true);
                        $hasData = Records::formHasData($name, $probe['form'], $eventId, $instance ?? 1);
                        $value = ''; $quoted = [];
                        if (in_array('@DEFAULT', $tags)) {
                            $quoted['default'] = Form::getValueInQuotesActionTag($annotation, '@DEFAULT');
                            $defaultValue = $pipe($quoted['default']);
                            if ($value == '' && $defaultValue != '' && $hasData === false) $value = br2nl($defaultValue);
                        }
                        if (in_array('@SETVALUE', $tags) || in_array('@PREFILL', $tags)) {
                            $which = in_array('@SETVALUE', $tags) ? '@SETVALUE' : '@PREFILL';
                            $quoted['set'] = Form::getValueInQuotesActionTag($annotation, $which);
                            $pipeValue = br2nl($pipe($quoted['set']));
                            if ($value != $pipeValue) $value = $pipeValue;
                        }
                        $row['value'] = $value; $row['type'] = 'string'; $row['truth'] = (bool)$hasData; $row['tags'] = $tags; $row['quoted'] = $quoted;
                    } elseif ($probe['kind'] === 'if') {   // @IF(condition, @HIDDEN, @READONLY): is the field hidden?
                        $annotation = '@IF(' . $probe['logic'] . ', @HIDDEN, @READONLY)';
                        $GLOBALS['hidden_edit'] = 1;   // an existing record being edited: @IF reads its data, not blank defaults
                        $resolved = Form::replaceIfActionTag($annotation, $pid, $name, $eventId, $probe['form'], $instance ?? 1);
                        $row['value'] = $resolved; $row['type'] = 'string'; $row['truth'] = (strpos($resolved, '@HIDDEN') !== false);
                    } else { // calc, calctext, calcdate
                        // every calculated field of the project at once, as REDCap's saveCalcFields does (one field at a time, Records::getData would not set
                        // $hasRepeatedInstances and a repeating form with no saved instance would get no blank instance 1); computed once per record and event
                        $cacheKey = $name . '|' . $eventId;
                        if (!isset($calcCache[$cacheKey])) $calcCache[$cacheKey] = Calculate::calculateMultipleFields([$name], $allCalcFields, false, $eventId, null, $Proj);
                        $calcs = $calcCache[$cacheKey];
                        $cell = $instance === null ? ($calcs[$name][$eventId][''][''][$probe['field']] ?? null)
                            : ($calcs[$name][$eventId][in_array($probe['form'], $repeatingEventForms) ? '' : $probe['form']][$instance][$probe['field']] ?? null);
                        if ($cell !== null) { $row['value'] = $plain($cell['calc']); $row['type'] = get_debug_type($cell['calc']); }
                    }
                } catch (Throwable $e) { $row['threw'] = $e->getMessage(); }
                if (is_string($row['value']) && !mb_check_encoding($row['value'], 'UTF-8')) $row['value_hex'] = bin2hex($row['value']);   // REDCap cut a multibyte character: JSON cannot hold the bytes
                $row['errors'] = $errorCount() - $before;
                $results[] = $row;
            }
        }
    }
}
file_put_contents($resultFile, json_encode(['problems' => $problems, 'facts' => $facts, 'results' => $results], JSON_INVALID_UTF8_SUBSTITUTE | JSON_PARTIAL_OUTPUT_ON_ERROR));
echo count($results), " probes evaluated; save problems: ", count($problems), "\n";
