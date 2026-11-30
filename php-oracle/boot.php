<?php
// Bootstrap standing in for REDCap's root redcap_connect.php (not part of the upgrade zip): CLI -> init_global.php.
error_reporting(E_ALL & ~E_DEPRECATED);
$_SERVER += ['SERVER_NAME'=>'localhost','HTTP_HOST'=>'localhost','SERVER_PORT'=>'80','REQUEST_URI'=>'/redcap/','PHP_SELF'=>'/redcap/index.php','SCRIPT_NAME'=>'/redcap/index.php','REMOTE_ADDR'=>'127.0.0.1','HTTPS'=>''];
date_default_timezone_set('UTC');
define('PLUGIN', true); // like redcap_connect.php for non-page scripts
define('SUPER_USER', 1); // user context: the importing user is an admin
require_once '/redcap/redcap_v16.0.56/Config/init_global.php';
