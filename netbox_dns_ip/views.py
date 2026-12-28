import logging

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from dcim.filtersets import DeviceFilterSet
from dcim.models import Device
from netbox.object_actions import ObjectAction
from utilities.permissions import get_permission_for_model
from utilities.views import ConditionalLoginRequiredMixin, register_model_view
from virtualization.filtersets import VirtualMachineFilterSet
from virtualization.models import VirtualMachine

from .refresh import RefreshError, apply_plan, make_plans, setting

logger = logging.getLogger(__name__)


class RefreshIPView(ConditionalLoginRequiredMixin, View):
    """Preview for one object (GET with pk) or a list selection (POST); applies the ticked rows on _apply."""
    model = None
    filterset = None

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.has_perm(get_permission_for_model(self.model, 'change')):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self, request):
        related = ['role', 'primary_ip4', 'primary_ip6']
        if self.model is Device:
            related.append('virtual_chassis__master')
        return self.model.objects.restrict(request.user, 'change').select_related(*related).prefetch_related('tags')

    def list_url(self):
        return reverse(f'{self.model._meta.app_label}:{self.model._meta.model_name}_list')

    def return_url(self, request):
        url = request.POST.get('return_url')
        if url and url_has_allowed_host_and_scheme(url, allowed_hosts=None):
            return url
        return self.list_url()

    def get(self, request, pk=None):
        if pk is None:
            return redirect(self.list_url())
        obj = get_object_or_404(self.get_queryset(request), pk=pk)
        return self.preview(request, [obj], obj.get_absolute_url())

    def post(self, request, pk=None):
        if pk is not None:
            obj = get_object_or_404(self.get_queryset(request), pk=pk)
            objects, return_url = [obj], obj.get_absolute_url()
        else:
            qs, return_url = self.get_queryset(request), self.return_url(request)
            if request.POST.get('_all'):  # "select all N matching query" in the list
                qs = self.filterset(request.GET, qs, request=request).qs.distinct()
            else:
                qs = qs.filter(pk__in=[p for p in request.POST.getlist('pk') if p.isdigit()])
            limit = setting('max_objects')
            objects = list(qs[:limit + 1])
            if not objects:
                messages.warning(request, 'No objects selected.')
                return redirect(return_url)
            if len(objects) > limit:
                messages.error(request, f'More than {limit} objects selected, narrow the selection down.')
                return redirect(return_url)
        if '_apply' not in request.POST:
            return self.preview(request, objects, return_url)

        tokens = set(request.POST.getlist('apply'))
        if not tokens:
            messages.warning(request, 'No rows ticked, nothing changed.')
            return self.preview(request, objects, return_url)
        # Look up only the objects with a ticked row
        ticked = {t.split('|')[0] for t in tokens}
        done, failed, seen = [], [], set()
        for plan in make_plans([o for o in objects if str(o.pk) in ticked]):
            if not plan.changes or plan.token not in tokens:
                continue
            seen.add(plan.token)
            try:
                apply_plan(plan, request.user)
                done.append(f'{plan.obj} {plan.address}')
            except RefreshError as e:
                failed.append(f'{plan.obj} {plan.address}: {e}')
        if done:
            shown = ', '.join(done[:10]) + (f' and {len(done) - 10} more' if len(done) > 10 else '')
            messages.success(request, f'Primary IP set: {shown}')
        for message in failed:
            messages.error(request, message)
        if stale := len(tokens - seen):
            messages.warning(request, f'{stale} row(s) not applied: DNS or NetBox changed since the preview.')
        if failed or stale:
            return self.preview(request, list(self.get_queryset(request).filter(pk__in=[o.pk for o in objects])),
                                return_url)
        return redirect(return_url)

    def preview(self, request, objects, return_url):
        plans = make_plans(objects)
        order = {'set': 0, 'replace': 1, 'error': 2, 'none': 3, 'unchanged': 4}
        plans.sort(key=lambda p: order[p.action])  # stable: keeps the list order within an action
        return render(request, 'netbox_dns_ip/refresh.html', {
            'model': self.model,
            'objects': objects,
            'single': objects[0] if len(objects) == 1 else None,
            'plans': plans,
            'counts': [(a, n) for a in order if (n := sum(p.action == a for p in plans))],
            'changes': sum(p.changes for p in plans),
            'return_url': return_url,
        })


@register_model_view(Device, 'refresh_ip', path='refresh-ip')
@register_model_view(Device, 'bulk_refresh_ip', path='refresh-ip', detail=False)
class DeviceRefreshIPView(RefreshIPView):
    model = Device
    filterset = DeviceFilterSet


@register_model_view(VirtualMachine, 'refresh_ip', path='refresh-ip')
@register_model_view(VirtualMachine, 'bulk_refresh_ip', path='refresh-ip', detail=False)
class VMRefreshIPView(RefreshIPView):
    model = VirtualMachine
    filterset = VirtualMachineFilterSet


class BulkRefreshIP(ObjectAction):
    """ "Refresh IP" under the device and VM lists."""
    name = 'bulk_refresh_ip'
    label = 'Refresh IP'
    multi = True
    permissions_required = {'change'}
    template_name = 'netbox_dns_ip/bulk_button.html'


def add_bulk_actions():
    """
    NetBox has no API for adding bulk actions to core lists, so this extends the views' actions tuple.
    If the views change, the bulk button is missing but the rest of the plugin works.
    """
    try:
        from dcim.views import DeviceListView
        from virtualization.views import VirtualMachineListView

        for view in (DeviceListView, VirtualMachineListView):
            if BulkRefreshIP not in view.actions:
                view.actions = (*view.actions, BulkRefreshIP)
    except Exception:  # noqa: BLE001  any change in the core views
        logger.warning('Could not add "Refresh IP" to the device and VM lists')
