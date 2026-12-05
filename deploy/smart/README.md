# El SMART del disco externo

Marianne corre en un contenedor sin privilegios y no puede preguntar al disco por su SMART. Lo
hace el servidor: un temporizador de systemd ejecuta cada hora, como root, `marianne-smart.sh`,
que busca el disco por el UUID de una de sus particiones (su nombre, `sda`, `sdb`…, puede
cambiar), le pide el SMART con `smartctl -j -H -A -d sat` y deja la respuesta en
`/var/lib/marianne-smart/wd.json`, legible por todos. Marianne lo lee por el montaje `/host`.

- El fichero se escribe entero cada vez (uno temporal y luego se renombra), también cuando algo va
  mal: `"ok": false` con el motivo (`disco no conectado`, `smartctl falló (código N)`), nunca la
  lectura anterior.
- Con el disco en reposo no lo despierta (`-n standby`): deja `"standby": true` con la hora, y
  Marianne muestra los últimos valores que leyó.
- Necesita smartmontools (`sudo apt install smartmontools`; probado con la 7.4).

## Instalar

Desde la copia de Marianne del servidor (`~/docker/marianne`):

```sh
cd ~/docker/marianne/deploy/smart
sudo install -m 755 marianne-smart.sh /usr/local/sbin/marianne-smart
sudo install -m 644 marianne-smart.service marianne-smart.timer /etc/systemd/system/
sudo install -m 644 marianne-smart.conf.example /etc/marianne-smart.conf
sudo nano /etc/marianne-smart.conf    # SMART_UUID: el UUID de una partición del disco (lsblk -f)
sudo systemctl daemon-reload
sudo systemctl enable --now marianne-smart.timer
```

## Comprobar

```sh
sudo systemctl start marianne-smart.service     # una lectura ya, sin esperar a la hora
systemctl status marianne-smart.service          # "status=0/SUCCESS"; si falla, el motivo
systemctl list-timers marianne-smart.timer       # la próxima lectura
cat /var/lib/marianne-smart/wd.json | head -c 300; echo
docker exec marianne cat /host/var/lib/marianne-smart/wd.json | head -c 100; echo   # lo que ve Marianne
```

## Quitar

```sh
sudo systemctl disable --now marianne-smart.timer
sudo rm /etc/systemd/system/marianne-smart.{service,timer} /usr/local/sbin/marianne-smart /etc/marianne-smart.conf
sudo rm -r /var/lib/marianne-smart
```
