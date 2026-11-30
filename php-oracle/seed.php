<?php
// Create a project through REDCap's own test helper and import an ODM file with REDCap's own importer.
require __DIR__.'/boot.php';
$base = '/redcap/redcap_v16.0.56/UnitTests';
foreach (glob("$base/Utility/*.php") as $f) require_once $f;
require_once "$base/Helpers/ProjectImportHelper.php";
$odm = $argv[1];
$pid = ProjectImportHelper::createProjectWithOdm($odm, 'oracle');
echo "project_id=$pid\n";
$Proj = new Project($pid, true);
echo 'events: ', json_encode($Proj->getUniqueEventNames()), "\nfields: ", count($Proj->metadata), "\n";
