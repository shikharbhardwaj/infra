update-ubuntu-hosts:
	ansible-playbook -i hosts playbooks/update-ubuntu-hosts.yml

update-proxmox-hosts:
	ansible-playbook -i hosts playbooks/update-proxmox-hosts.yml

# Re-fetch tenzing's k3s admin kubeconfig (its client cert expires yearly).
# noble-03 is the only server node.
kubeconfig-tenzing:
	deployment/automation/update-kubeconfig-tenzing.sh $(NODE)

configure-container-host:
	ansible-playbook -i hosts playbooks/configure-container-host.yml

configure-node-exporter:
	ansible-playbook -i hosts playbooks/configure-node-exporter.yml

configure-llm-host:
	ansible-playbook -i hosts playbooks/configure-llm-host.yml

# saras is not in a group of its own, so this runs on saras only.
configure-saras-power:
	ansible-playbook -i hosts playbooks/configure-saras-power.yml

configure-saras-kvm:
	ansible-playbook -i hosts playbooks/configure-saras-kvm.yml

configure-isp-probes:
	ansible-playbook -i hosts playbooks/configure-isp-probes.yml

# One cluster only: make configure-qdevice LIMIT=pve_cluster_del,qnetd_hosts
configure-qdevice:
	ansible-playbook -i hosts playbooks/configure-qdevice.yml $(if $(LIMIT),--limit $(LIMIT))
