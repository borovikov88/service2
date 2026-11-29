<?php
class ControllerExtensionModuleRovikConsultant extends Controller {
    public function install() {
        $this->load->model('setting/event');
        $this->model_setting_event->deleteEventByCode('rovik_consultant');
        $this->model_setting_event->addEvent('rovik_consultant', 'catalog/view/common/footer/after',
            'extension/module/rovik_consultant/footer');
    }

    public function uninstall() {
        $this->load->model('setting/event');
        $this->model_setting_event->deleteEventByCode('rovik_consultant');
    }

    public function index() {
        $this->load->language('extension/module/rovik_consultant');
        $this->session->data['success'] = $this->language->get('text_configured');
        $this->response->redirect($this->url->link('marketplace/extension',
            'user_token=' . $this->session->data['user_token'] . '&type=module', true));
    }
}
