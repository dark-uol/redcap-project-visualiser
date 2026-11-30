-- What install.php does after loading install.sql + install_data.sql
USE redcap;
UPDATE redcap_config SET value = '16.0.56' WHERE field_name = 'redcap_version';
UPDATE redcap_config SET value = '1' WHERE field_name = 'is_development_server';
REPLACE INTO redcap_history_version (`date`, redcap_version) VALUES (CURDATE(), '16.0.56');
