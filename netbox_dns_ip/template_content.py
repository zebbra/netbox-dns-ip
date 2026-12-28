from django.urls import reverse
from django.utils.html import format_html

from netbox.plugins import PluginTemplateExtension
from utilities.permissions import get_permission_for_model


class RefreshIPButton(PluginTemplateExtension):
    models = ['dcim.device', 'virtualization.virtualmachine']

    def buttons(self):
        obj = self.context['object']
        if not self.context['request'].user.has_perm(get_permission_for_model(obj, 'change'), obj):
            return ''
        return format_html(
            '<a href="{}" class="btn btn-primary" title="Set the primary IP from DNS, preview first">'
            '<i class="mdi mdi-ip-network" aria-hidden="true"></i> Refresh IP</a>',
            reverse(f'{obj._meta.app_label}:{obj._meta.model_name}_refresh_ip', kwargs={'pk': obj.pk}),
        )


template_extensions = [RefreshIPButton]
