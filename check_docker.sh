#!/bin/bash

echo "Checking Docker version..."
docker --version

echo "\nChecking Docker info..."
docker info

echo "\nListing all Docker containers (including stopped)..."
docker ps -a

echo "\nListing all Docker images..."
docker images

if [ -f /etc/docker/daemon.json ]; then
  echo "\nDisplaying Docker daemon configuration (/etc/docker/daemon.json)..."
  cat /etc/docker/daemon.json
else
  echo "\nNo Docker daemon configuration file found at /etc/docker/daemon.json"
fi
