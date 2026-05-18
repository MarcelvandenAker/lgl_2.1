# Automatisch deployen naar PythonAnywhere

Elke keer dat je naar `main` pusht, deployt GitHub Actions automatisch naar letsgetlost.fun.

## Eenmalige setup

### Stap 1 — SSH key aanmaken

Op je lokale machine (of in PythonAnywhere console):

```bash
ssh-keygen -t ed25519 -C "github-deploy-lgl" -f ~/.ssh/github_deploy
```

Dit maakt twee bestanden:
- `~/.ssh/github_deploy` → **private key** (komt in GitHub)
- `~/.ssh/github_deploy.pub` → **public key** (komt op PythonAnywhere)

### Stap 2 — Public key op PythonAnywhere zetten

In de PythonAnywhere console:

```bash
cat ~/.ssh/github_deploy.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
```

### Stap 3 — PythonAnywhere API token ophalen

Ga naar: https://eu.pythonanywhere.com/user/LenD/account/#api_token

Klik op **Create new API token** en kopieer de token.

### Stap 4 — GitHub Secrets instellen

Ga naar je repo: https://github.com/MarcelvandenAker/lgl_2.0
→ Settings → Secrets and variables → Actions → New repository secret

Voeg twee secrets toe:

| Naam | Waarde |
|---|---|
| `PA_SSH_KEY` | Inhoud van `~/.ssh/github_deploy` (de private key, begint met `-----BEGIN`) |
| `PA_API_TOKEN` | De API token uit stap 3 |

### Stap 5 — Workflow bestand toevoegen aan je repo

Zet het bestand `deploy.yml` in je repo op deze locatie:
```
.github/
  workflows/
    deploy.yml
```

Push naar main — GitHub Actions doet de rest.

## Hoe werkt het?

```
git push origin main
      ↓
GitHub Actions start automatisch
      ↓
SSH verbinding naar PythonAnywhere
      ↓
git pull origin main in /home/LenD/LGL
      ↓
pip install -r requirements.txt (als er nieuwe packages zijn)
      ↓
Flask herstart via PythonAnywhere API
      ↓
letsgetlost.fun draait de nieuwe versie
```

## Controleren

Na een push kun je de voortgang zien op:
https://github.com/MarcelvandenAker/lgl_2.0/actions

## Virtualenv

Als je virtualenv anders heet dan `lgl_venv`, pas dan deze regel aan in `deploy.yml`:
```yaml
source /home/LenD/.virtualenvs/lgl_venv/bin/activate 2>/dev/null || true
```

Controleer de naam met:
```bash
ls ~/.virtualenvs/
```