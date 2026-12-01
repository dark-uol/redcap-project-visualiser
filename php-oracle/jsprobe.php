<?php
// What REDCap's data entry PAGE gives the browser, for the synthetic project's records: the branching and calculation JavaScript the page
// builds (DataEntry::getBranchingFields / getCalcFields -> BranchingLogic / Calculate -> exportBranchingJS / exportJS, which pipe the smart
// variables and prefix event names) and the inputs the page holds (the form's fields, the hidden fields of other forms, DataEntry::
// addHiddenFieldsRepeatingInstances, Form::addHiddenFieldsOtherEvents). Evaluated afterwards by js_oracle.mjs with REDCap's own base.js.
// usage: jsprobe.php <odm path in the container> [spec] [out]
require __DIR__.'/boot.php';
$base = '/redcap/redcap_v16.0.56/UnitTests';
foreach (glob("$base/Utility/*.php") as $f) require_once $f;
require_once "$base/Helpers/ProjectImportHelper.php";
$odm = $argv[1];
$specFile = $argv[2] ?? '/out/synth_spec.json';
$resultFile = $argv[3] ?? '/out/synth_js.json';

$pid = ProjectImportHelper::createProjectWithOdm($odm, 'synthetic');
define('PROJECT_ID', $pid);
if (!defined('USERID')) define('USERID', 'unit-test-user');
if (!defined('PAGE')) define('PAGE', 'DataEntry/index.php');
$Proj = new Project($pid, true);
$GLOBALS['Proj'] = $Proj; $GLOBALS['table_pk'] = $Proj->table_pk; $GLOBALS['status'] = 0; $GLOBALS['draft_mode'] = 0; $GLOBALS['longitudinal'] = $Proj->longitudinal;
$GLOBALS['missingDataCodes'] = parseEnum($Proj->project['missing_data_codes'] ?? '');
$GLOBALS['project_encoding'] = $Proj->project['project_encoding'] ?? null;
$GLOBALS['hidden_edit'] = 1;
$eventIds = array_flip($Proj->getUniqueEventNames());
$eventNames = $Proj->getUniqueEventNames();
$pk = $Proj->table_pk;
$spec = json_decode(file_get_contents($specFile), true);

// the records, saved as probe.php saves them
$boxes = fn(array $codes) => array_fill_keys($codes, '1');
foreach ($spec['records'] as $record) {
    $name = $record['name'];
    $data = [$name => [$eventIds[$spec['firstEvent'] ?? 'baseline_arm_1'] => [$pk => $name]]];
    foreach ($record['events'] as $event => $values) foreach ($values as $variable => $value) {
        if ($Proj->isCheckbox($variable)) { if ($value) $data[$name][$eventIds[$event]][$variable] = $boxes($value); }
        elseif ($value !== '') $data[$name][$eventIds[$event]][$variable] = $value;
    }
    foreach ($record['repeat'] as $event => $forms) foreach ($forms as $form => $instances) foreach ($instances as $instance => $values) foreach ($values as $variable => $value) {
        if ($Proj->isCheckbox($variable)) { if ($value) $data[$name]['repeat_instances'][$eventIds[$event]][$form][$instance][$variable] = $boxes($value); }
        elseif ($value !== '') $data[$name]['repeat_instances'][$eventIds[$event]][$form][$instance][$variable] = $value;
    }
    Records::saveData(['project_id'=>$pid, 'dataFormat'=>'array', 'data'=>$data, 'overwriteBehavior'=>'overwrite', 'commitData'=>true, 'skipCalcFields'=>true, 'performAutoCalc'=>false]);
}


// a data access group, and the records in it (spec "dag"), as probe.php does
if (!empty($spec['dag'])) {
    db_query("insert into redcap_data_access_groups (project_id, group_name) values ($pid, '".db_escape($spec['dag']['name'])."')");
    $groupId = db_insert_id();
    foreach ($spec['dag']['records'] as $dagRecord) {
        db_query("insert into ".Records::getDataTable($pid)." (project_id, event_id, record, field_name, value) values ($pid, ".(int)$eventIds[$spec['firstEvent'] ?? 'baseline_arm_1'].", '".db_escape($dagRecord)."', '__GROUPID__', '$groupId')");
        db_query("update redcap_record_list set dag_id = $groupId where project_id = $pid and record = '".db_escape($dagRecord)."'");
    }
    $Proj = new Project($pid, true); $GLOBALS['Proj'] = $Proj; $GLOBALS['longitudinal'] = $Proj->longitudinal;
}

// <input ... name=".." value=".."> elements of REDCap's HTML, per <form name="..">
function parseInputs(string $html, string $defaultForm): array {
    $forms = []; $current = $defaultForm;
    preg_match_all('/<form\s+name="([^"]+)"|<input\b([^>]*)>/i', $html, $matches, PREG_SET_ORDER);
    foreach ($matches as $match) {
        if (!empty($match[1])) { $current = $match[1]; continue; }
        $attributes = [];
        preg_match_all('/([a-z_-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')/i', $match[2], $pairs, PREG_SET_ORDER);
        foreach ($pairs as $pair) $attributes[strtolower($pair[1])] = html_entity_decode($pair[2] !== '' ? $pair[2] : ($pair[3] ?? ''), ENT_QUOTES);
        if (isset($attributes['name'])) $forms[$current][$attributes['name']] = $attributes['value'] ?? '';
    }
    return $forms;
}
function displayedValue(string $variable, string $value): string {
    global $Proj;
    $meta = $Proj->getMetadata()[$variable] ?? null;
    if (!$meta || $meta['element_type'] !== 'text' || $value === '') return $value;
    $validation = (string)$meta['element_validation_type'];
    [$date, $time] = array_pad(explode(' ', $value), 2, '');
    if (substr($validation, -4) === '_mdy') return trim(DateTimeRC::date_ymd2mdy($date) . ' ' . $time);
    if (substr($validation, -4) === '_dmy') return trim(DateTimeRC::date_ymd2dmy($date) . ' ' . $time);
    return $value;
}

$smartNames = [];
foreach ($spec['probes'] as $probe) {
    preg_match_all('/\[([a-z][a-z0-9]*(?:-[a-z0-9]+)+)\]/', $probe['logic'], $found);
    foreach ($found[1] as $token) $smartNames[$token] = $token;
}
$formsWithProbes = [];
foreach ($spec['probes'] as $probe) $formsWithProbes[$probe['form']] = true;
$instancesOf = fn(array $record, string $event, string $form): array => array_map('intval', array_keys($record['repeat'][$event][$Proj->isRepeatingEvent($eventIds[$event]) ? '' : $form] ?? []));

$pages = [];
foreach ($spec['records'] as $record) {
    $name = $record['name'];
    foreach (array_keys($formsWithProbes) as $form) {
        foreach ($eventNames as $eventId => $eventName) {
            if (!in_array($form, $Proj->eventsForms[$eventId] ?? [])) continue;
            $repeats = $Proj->isRepeatingEvent($eventId) || $Proj->isRepeatingForm($eventId, $form);
            foreach ($repeats ? ($instancesOf($record, $eventName, $form) ?: [1]) : [null] as $instance) {
                $_GET = ['event_id' => $eventId, 'page' => $form, 'id' => $name, 'instance' => $instance ?? 1];
                $GLOBALS['fetched'] = $name;
                $GLOBALS['repeatingFieldsEventInfo'] = [];
                $GLOBALS['bl'] = $bl = new BranchingLogic();
                $GLOBALS['cp'] = $cp = new Calculate();
                $page = ['record' => $name, 'event' => $eventName, 'form' => $form, 'instance' => $instance, 'error' => null];
                try {
                    // as DataEntry::buildFormData does
                    [$calcTriggers, $calcFields] = DataEntry::getCalcFields($form);
                    foreach ($calcTriggers as $field => $enum) {
                        $metadata = $Proj->getMetadata();
                        $misc = $metadata[$field]['misc'];
                        if ($misc !== null && strpos($misc, '@IF') !== false && strpos($misc, '@CALC') !== false) {
                            $misc = Form::replaceIfActionTag($misc, $pid, addDDEending($name), $eventId, $form, $_GET['instance']);
                            if (strpos($misc, '@CALC') === false) continue;
                            $metadata[$field]['misc'] = $misc;
                        }
                        $cp->feedEquation($field, $enum, $metadata[$field]);
                    }
                    [$branchingTriggers, $branchingFields] = DataEntry::getBranchingFields($form);
                    foreach ($branchingTriggers as $field => $enum) $bl->feedBranchingEquation($field, $enum);
                    $branchingScript = $bl->exportBranchingJS();
                    $calculationScript = $cp->exportJS();
                    preg_match('/var BranchingLogic = (.*?);\nsetupBranchingLogic/s', $branchingScript, $found);
                    $page['branching'] = json_decode($found[1] ?? '{}', true)['jsCode'] ?? [];
                    preg_match('/var Calculations = (.*?);\nsetupCalculations/s', $calculationScript, $found);
                    $calculations = json_decode($found[1] ?? '{}', true);
                    $page['calculations'] = $calculations['jsCode'] ?? [];
                    $page['resultChecks'] = $calculations['resultChecks'] ?? [];

                    // the inputs: the form's own fields and the fields of other forms the logic reads (rows as DataEntry/index.php queries them)
                    $wanted = array_merge($Proj->getFormFields($form), array_map(fn($f) => (($d = strpos($f, '.')) !== false) ? substr($f, $d + 1) : $f, array_merge($branchingFields, $calcFields)));
                    $wanted = array_values(array_unique(array_filter($wanted, fn($f) => isset($Proj->getMetadata()[$f]))));
                    $hasRepeating = $Proj->hasRepeatingFormsEvents();
                    $isCheckboxField = fn($f) => $Proj->isCheckbox($f);
                    $dataTable = Records::getDataTable($pid);
                    $query = db_query("select field_name, value, if (instance is null,1,instance) as instance from $dataTable where project_id = $pid and event_id = $eventId and record = '".db_escape($name)."' and field_name in ('".implode("','", array_map('db_escape', $wanted))."')");
                    $elementData = [];
                    while ($row = db_fetch_assoc($query)) {
                        $thisForm = $Proj->getMetadata()[$row['field_name']]['form_name'] ?? '';
                        $isRepeatingForm = $Proj->isRepeatingForm($eventId, $thisForm);
                        $isRepeatingEvent = $Proj->isRepeatingEvent($eventId);
                        if ($hasRepeating && $row['instance'] != $_GET['instance'] && (($isRepeatingForm && $thisForm == $form) || $isRepeatingEvent)) continue;
                        elseif (!$isRepeatingForm && !$isRepeatingEvent && $row['instance'] > 1) continue;
                        if ($isCheckboxField($row['field_name'])) $elementData[$row['field_name']][] = $row['value']; else $elementData[$row['field_name']] = $row['value'];
                    }
                    $own = [];
                    foreach ($wanted as $field) {
                        if ($isCheckboxField($field)) {
                            foreach (parseEnum($Proj->getMetadata()[$field]['element_enum']) as $code => $label)
                                $own['__chk__'.$field.'_RC_'.DataEntry::replaceDotInCheckboxCoding($code)] = in_array((string)$code, array_map('strval', $elementData[$field] ?? []), true) ? (string)$code : '';
                        } else $own[$field] = displayedValue($field, (string)($elementData[$field] ?? ''));
                    }
                    $inputs = ['form' => $own];
                    $merge = function (array $more) use (&$inputs) { foreach ($more as $formName => $values) foreach ($values as $k => $v) $inputs[$formName][$k] = $v; };
                    $merge(parseInputs(DataEntry::addHiddenFieldsRepeatingInstances(), 'form'));
                    $merge(parseInputs(Form::addHiddenFieldsOtherEvents($name, $eventId, $form, $_GET['instance']), 'form'));
                    $page['inputs'] = $inputs;
                    // @DEFAULT / @SETVALUE: the value the drawn form puts in the field (DataEntry::renderFormRow), for fields of this form
                    $page['tags'] = [];
                    foreach ($Proj->getFormFields($form) as $tagField) {
                        $misc = $Proj->getMetadata()[$tagField]['misc'] ?? '';
                        if (!is_string($misc) || (strpos($misc, '@DEFAULT') === false && strpos($misc, '@SETVALUE') === false && strpos($misc, '@PREFILL') === false)) continue;
                        if ($Proj->getMetadata()[$tagField]['element_type'] == 'file') continue;
                        $_GET = ['id' => $name, 'event_id' => $eventId, 'page' => $form, 'instance' => $instance ?? 1];
                        $hasSet = strpos($misc, '@SETVALUE') !== false || strpos($misc, '@PREFILL') !== false;
                        $pre = Form::getValueInQuotesActionTag($misc, $hasSet ? (strpos($misc, '@SETVALUE') !== false ? '@SETVALUE' : '@PREFILL') : '@DEFAULT');
                        $piped = Piping::replaceVariablesInLabel($pre, $name, $eventId, $instance ?? 1, array(), false, null, false, "", 1, false, false, $form, null, true);
                        $page['tags'][$tagField] = ['kind' => $hasSet ? 'setvalue' : 'default', 'piped' => $piped, 'hasData' => (bool)Records::formHasData($name, $form, $eventId, $instance ?? 1)];
                    }
                    // what REDCap's server pipes into the logic for each smart variable the probes use (Piping::pipeSpecialTags, as getBranchingFields calls it)
                    $page['smart'] = [];
                    foreach ($smartNames as $token) {
                        $page['smart'][$token] = Piping::pipeSpecialTags('[' . $token . ']', PROJECT_ID, $name, $eventId, $_GET['instance'], USERID, true, null, $form, false, false, false, true, false, false, true);
                    }
                } catch (Throwable $e) { $page['error'] = $e->getMessage() . ' @' . basename($e->getFile()) . ':' . $e->getLine(); }
                $pages[] = $page;
            }
        }
    }
}
$fields = [];
foreach ($Proj->getMetadata() as $variable => $meta) $fields[$variable] = ['form' => $meta['form_name'], 'type' => $meta['element_type'], 'validation' => $meta['element_validation_type'], 'codes' => array_map('strval', array_keys(parseEnum($meta['element_enum'] ?? '')))];
// the records as REDCap kept them (it drops values that fail a field's validation, among other things)
$stored = [];
foreach ($spec['records'] as $record) {
    $data = Records::getData(['project_id'=>$pid, 'records'=>[$record['name']], 'returnEmptyEvents'=>true, 'decimalCharacter'=>'.'])[$record['name']] ?? [];
    $entry = ['name' => $record['name'], 'events' => [], 'repeat' => []];
    $flatten = function (array $values) use ($Proj) {
        $out = [];
        foreach ($values as $variable => $value) {
            if (is_array($value)) { $codes = array_keys(array_filter($value, fn($v) => (string)$v === '1' || ($v !== '0' && $v !== '' && $v !== 0))); if ($codes) $out[$variable] = array_map('strval', $codes); }
            elseif ($value !== '' && $value !== null) $out[$variable] = (string)$value;
        }
        return $out;
    };
    foreach ($data as $eventId => $values) {
        if ($eventId === 'repeat_instances') {
            foreach ($values as $repeatEventId => $forms) foreach ($forms as $form => $instances) foreach ($instances as $instance => $instanceValues)
                $entry['repeat'][$eventNames[$repeatEventId]][$form][(string)$instance] = $flatten($instanceValues);
        } else $entry['events'][$eventNames[$eventId]] = $flatten($values);
    }
    $stored[] = $entry;
}
$repeatingEvents = []; $repeatingForms = []; $eventsOfForm = [];
foreach ($eventNames as $eventId => $eventName) {
    if ($Proj->isRepeatingEvent($eventId)) $repeatingEvents[] = $eventName;
    foreach ($Proj->eventsForms[$eventId] ?? [] as $form) {
        $eventsOfForm[$form][] = $eventName;
        if ($Proj->isRepeatingForm($eventId, $form)) $repeatingForms[] = [$eventName, $form];
    }
}
file_put_contents($resultFile, json_encode(['stored' => $stored, 'allowedTags' => ALLOWED_TAGS, 'repeatingEvents' => $repeatingEvents, 'repeatingForms' => $repeatingForms, 'eventsOfForm' => $eventsOfForm, 'missingDataCodes' => $GLOBALS['missingDataCodes'], 'fields' => $fields, 'pages' => $pages], JSON_INVALID_UTF8_SUBSTITUTE | JSON_PARTIAL_OUTPUT_ON_ERROR));
echo count($pages), " pages built; errors: ", count(array_filter($pages, fn($p) => $p['error'])), "\n";
foreach (array_slice(array_filter($pages, fn($p) => $p['error']), 0, 3) as $p) echo $p['error'], "\n";
