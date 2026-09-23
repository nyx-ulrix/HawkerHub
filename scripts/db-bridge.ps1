<#
.SYNOPSIS
  Reach Deployer's managed MariaDB and MongoDB from this Windows PC.

.DESCRIPTION
  Deployer runs its databases as Docker containers inside the WSL distro `deployer` on an
  internal network and publishes no database ports (only the dashboard on :8080). HawkerHub's
  app, ETL, worker, tests and benchmark use real database drivers (PyMySQL, PyMongo), so this
  script starts two tiny socat containers on the same Docker network that forward

      127.0.0.1:13306  ->  deployer-mariadb-1:3306
      127.0.0.1:27018  ->  deployer-mongodb-1:27017

  Both listeners bind to loopback only. Nothing in Deployer itself is modified; `stop` removes
  the two containers again. Credentials still come from Deployer (Databases -> Connection).

.EXAMPLE
  .\scripts\db-bridge.ps1 start
  .\scripts\db-bridge.ps1 status
  .\scripts\db-bridge.ps1 stop
#>
param(
    [ValidateSet("start", "stop", "status")] [string] $Action = "start",
    [string] $Distro = "deployer",
    [int] $SqlPort = 13306,
    [int] $MongoPort = 27018
)

$ErrorActionPreference = "Stop"

function Invoke-Docker([string] $cmd) {
    $out = & wsl -d $Distro -- sh -c $cmd 2>&1
    if ($LASTEXITCODE -ne 0) { throw "docker failed: $cmd`n$out" }
    return $out
}

switch ($Action) {
    "start" {
        # The database containers' network name comes from the compose project (normally deployer_backend).
        $networks = (Invoke-Docker "docker inspect deployer-mariadb-1 -f '{{json .NetworkSettings.Networks}}'") | ConvertFrom-Json
        $network = @($networks.PSObject.Properties.Name)[0]
        if (-not $network) { throw "deployer-mariadb-1 is not running (is Deployer started?)" }
        Invoke-Docker "docker rm -f hh-bridge-sql hh-bridge-mongo >/dev/null 2>&1; true" | Out-Null
        # Deployer's backend network is `internal: true`, so Docker refuses to publish ports for containers
        # attached only to it: start each bridge on the default network (published port), then join the backend.
        Invoke-Docker "docker run -d --name hh-bridge-sql   --restart unless-stopped -p 127.0.0.1:${SqlPort}:3306   alpine/socat TCP-LISTEN:3306,fork,reuseaddr TCP:deployer-mariadb-1:3306 && docker network connect $network hh-bridge-sql" | Out-Null
        Invoke-Docker "docker run -d --name hh-bridge-mongo --restart unless-stopped -p 127.0.0.1:${MongoPort}:27017 alpine/socat TCP-LISTEN:27017,fork,reuseaddr TCP:deployer-mongodb-1:27017 && docker network connect $network hh-bridge-mongo" | Out-Null
        Write-Host "bridge up on network '$network': MariaDB 127.0.0.1:$SqlPort, MongoDB 127.0.0.1:$MongoPort"
    }
    "stop" {
        Invoke-Docker "docker rm -f hh-bridge-sql hh-bridge-mongo >/dev/null 2>&1; true" | Out-Null
        Write-Host "bridge removed"
    }
    "status" {
        Invoke-Docker "docker ps -a --filter name=hh-bridge --format '{{.Names}}  {{.Status}}  {{.Ports}}'"
    }
}
