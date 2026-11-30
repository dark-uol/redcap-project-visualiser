<?php
// What REDCap pipes for the session/server smart variables when there is no logged-in user (a script, a cron job, an export): USERID unset/null.
require __DIR__.'/boot.php';
$base = '/redcap/redcap_v16.0.56/UnitTests';
foreach (glob("$base/Utility/*.php") as $f) require_once $f;
require_once "$base/Helpers/ProjectImportHelper.php";
$pid = ProjectImportHelper::createProjectWithOdm('/work/fixtures/synthetic.xml', 'synthetic');
define('PROJECT_ID', $pid);
if (!defined('PAGE')) define('PAGE', 'DataEntry/index.php');
$Proj = new Project($pid, true);
$GLOBALS['Proj'] = $Proj; $GLOBALS['table_pk'] = $Proj->table_pk; $GLOBALS['status'] = 0; $GLOBALS['draft_mode'] = 0; $GLOBALS['longitudinal'] = $Proj->longitudinal;
$eventId = array_key_first($Proj->getUniqueEventNames());
$tokens = ['user-name','user-fullname','user-email','user-role-label','user-role-name','user-role-id','user-dag-name','user-dag-label','user-dag-id','project-id','project-title','redcap-version','redcap-url','is-form','is-survey','record-dag-name','record-dag-id','record-dag-label','event-id','survey-queue-url','survey-link','survey-id','survey-title','instrument-url','form-url:demo','app-title','redcap-base-url','user-id'];
$out = [];
foreach ($tokens as $t) $out[$t] = Piping::pipeSpecialTags('[' . $t . ']', $pid, 'r1', $eventId, 1, null, true, null, 'demo', false, false, false, true, false, false, true);
file_put_contents('/out/env_oracle.json', json_encode($out));
// the event export as REDCap's API builds it (API/event/export.php), to check the adapter's keys
file_put_contents('/out/api_events.json', json_encode(Project::getEventRecords([], $Proj->project['scheduling'], true)));
echo json_encode($out), "\n";
