<?php
class ControllerExtensionModuleRovikConsultant extends Controller {
    public function footer(&$route, &$data, &$output) {
        $tag = '__PUBLIC_EMBED__';
        if (!is_string($output) || strpos($output, $tag) !== false) {
            return;
        }
        $end = strripos($output, '</body>');
        $output = $end === false ? $output . $tag : substr_replace($output, $tag, $end, 0);
    }
}
