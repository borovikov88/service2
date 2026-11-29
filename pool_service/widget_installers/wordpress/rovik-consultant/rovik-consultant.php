<?php
/**
 * Plugin Name: Ровик — консультант на сайте
 * Description: Подключает консультанта, настроенного в Service2.
 * Version: 1.0
 */
defined('ABSPATH') || exit;
add_action('wp_footer', static function () {
    echo '__PUBLIC_EMBED__';
}, 90);
