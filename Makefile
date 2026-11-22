update-ubuntu-hosts:
	ansible-playbook -i hosts playbooks/update-ubuntu-hosts.yml

update-proxmox-hosts:
	ansible-playbook -i hosts playbooks/update-proxmox-hosts.yml

# Re-fetch tenzing's k3s admin kubeconfig (its client cert expires yearly).
# Other server node: make kubeconfig-tenzing NODE=tenzing-noble-01
kubeconfig-tenzing:
	deployment/automation/update-kubeconfig-tenzing.sh $(NODE)

configure-node-exporter:
	ansible-playbook -i hosts playbooks/configure-node-exporter.yml

configure-isp-probes:
	ansible-playbook -i hosts playbooks/configure-isp-probes.yml

# One cluster only: make configure-qdevice LIMIT=pve_cluster_del,qnetd_hosts
configure-qdevice:
	ansible-playbook -i hosts playbooks/configure-qdevice.yml $(if $(LIMIT),--limit $(LIMIT))

# Needs the ansible vault (pass.sh -> Bitwarden) and a machine on saras's LAN.
bootstrap-edmund:
	ansible-playbook -i hosts --vault-password-file pass.sh playbooks/bootstrap-edmund.yml
